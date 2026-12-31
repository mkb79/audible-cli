package audible.l1oracle;

import android.media.MediaCodec;
import android.media.MediaCrypto;
import android.media.MediaDrm;
import android.os.SystemClock;
import android.util.Base64;
import android.util.Log;

import org.json.JSONArray;
import org.json.JSONObject;

import java.io.BufferedReader;
import java.io.BufferedWriter;
import java.io.FileOutputStream;
import java.io.InputStreamReader;
import java.io.OutputStreamWriter;
import java.io.RandomAccessFile;
import java.math.BigInteger;
import android.net.LocalServerSocket;
import android.net.LocalSocket;
import java.nio.ByteBuffer;
import java.util.Arrays;
import java.util.HashMap;
import java.util.UUID;

/**
 * Widevine L1 decrypt helper for audible-cli.
 *
 * Runs on the phone under the adb shell user (no APK, no Activity):
 *
 *   CLASSPATH=/data/local/tmp/audible-l1.jar app_process /system/bin audible.l1oracle.Main
 *
 * and speaks newline-delimited JSON on the abstract unix socket
 * "audible_l1_oracle" (host: adb forward tcp:PORT localabstract:audible_l1_oracle).
 *
 * The content key never leaves the TEE. Decryption uses the normal playback
 * path (MediaCodec + MediaCrypto, OEMCrypto_DecryptCTR) but the component that
 * receives the plaintext is the AOSP passthrough decoder
 * "OMX.google.raw.decoder" (audio/raw), which copies its input unchanged to
 * its output. Nothing is decoded, so the decrypted E-AC-3 bitstream itself is
 * what we read back.
 */
public final class Main {
    private static final UUID WIDEVINE_UUID =
            UUID.fromString("edef8ba9-79d6-4ace-a3c8-27dcd51d21ed");
    private static final String SOCKET_NAME = "audible_l1_oracle";
    private static final String TAG = "audible_l1";
    private static final String PASSTHROUGH_CODEC = "OMX.google.raw.decoder";
    private static final String PASSTHROUGH_MIME = "audio/raw";

    private final Object drmLock = new Object();
    private MediaDrm mediaDrm;
    private byte[] sessionId;

    public static void main(String[] args) {
        // MediaDrm reads the calling app's package name from the current
        // ActivityThread (ActivityThread.currentOpPackageName()). A bare
        // app_process has none, so stand up the system ActivityThread, which
        // provides the "android" package context (same trick scrcpy uses).
        try {
            if (android.os.Looper.myLooper() == null) {
                android.os.Looper.prepareMainLooper();
            }
            java.lang.reflect.Method systemMain = Class.forName("android.app.ActivityThread")
                    .getDeclaredMethod("systemMain");
            systemMain.setAccessible(true);
            systemMain.invoke(null);
        } catch (Exception e) {
            Log.w(TAG, "ActivityThread.systemMain failed: " + e);
        }
        new Main().serve();
    }

    private void serve() {
        try {
            mediaDrm = new MediaDrm(WIDEVINE_UUID);
        } catch (Exception e) {
            Log.e(TAG, "MediaDrm unavailable: " + e);
            return;
        }
        try {
            LocalServerSocket server = new LocalServerSocket(SOCKET_NAME);
            Log.i(TAG, "listening on " + SOCKET_NAME);
            while (true) {
                LocalSocket client = server.accept();
                try {
                    handle(client);
                } catch (Exception e) {
                    Log.e(TAG, "client error: " + e);
                } finally {
                    try {
                        client.close();
                    } catch (Exception ignored) {
                    }
                }
            }
        } catch (Exception e) {
            Log.e(TAG, "server error: " + e);
        }
    }

    private void handle(LocalSocket client) throws Exception {
        BufferedReader in = new BufferedReader(new InputStreamReader(client.getInputStream(), "UTF-8"));
        final BufferedWriter out = new BufferedWriter(new OutputStreamWriter(client.getOutputStream(), "UTF-8"));
        String line;
        while ((line = in.readLine()) != null) {
            if (line.trim().isEmpty()) {
                continue;
            }
            JSONObject req = new JSONObject(line);
            int id = req.optInt("id", 0);
            String cmd = req.optString("cmd", "");
            if (cmd.equals("quit")) {
                send(out, ok(id, new JSONObject()));
                System.exit(0);
            }
            try {
                JSONObject result = dispatch(cmd, req, out, id);
                send(out, ok(id, result));
            } catch (Exception e) {
                Log.e(TAG, cmd + " failed", e);
                JSONObject err = new JSONObject();
                err.put("error", e.toString());
                err.put("stack", Log.getStackTraceString(e));
                send(out, err(id, err));
            }
        }
    }

    private JSONObject dispatch(String cmd, JSONObject req, BufferedWriter out, int id) throws Exception {
        if (cmd.equals("health")) {
            return health();
        } else if (cmd.equals("challenge")) {
            return challenge(req);
        } else if (cmd.equals("response")) {
            return response(req);
        } else if (cmd.equals("provision")) {
            synchronized (drmLock) {
                return provision();
            }
        } else if (cmd.equals("close")) {
            return close();
        } else if (cmd.equals("decrypt")) {
            return decrypt(req, out, id);
        }
        throw new IllegalArgumentException("unknown command " + cmd);
    }

    // ---------------------------------------------------------------- protocol

    private JSONObject health() throws Exception {
        JSONObject json = new JSONObject();
        json.put("widevineSupported", MediaDrm.isCryptoSchemeSupported(WIDEVINE_UUID));
        json.put("vendor", prop("vendor"));
        json.put("version", prop("version"));
        json.put("description", prop("description"));
        json.put("algorithms", prop("algorithms"));
        json.put("securityLevel", prop("securityLevel"));
        synchronized (drmLock) {
            json.put("sessionOpen", sessionId != null);
        }
        return json;
    }

    private String prop(String name) {
        try {
            return mediaDrm.getPropertyString(name);
        } catch (Exception e) {
            return "";
        }
    }

    private JSONObject challenge(JSONObject req) throws Exception {
        byte[] pssh = Base64.decode(req.getString("pssh"), Base64.DEFAULT);
        synchronized (drmLock) {
            if (sessionId != null) {
                try {
                    mediaDrm.closeSession(sessionId);
                } catch (Exception ignored) {
                }
            }
            try {
                sessionId = mediaDrm.openSession();
            } catch (android.media.NotProvisionedException e) {
                // A fresh uid (e.g. the adb shell user) has no provisioning yet.
                provision();
                sessionId = mediaDrm.openSession();
            }
            MediaDrm.KeyRequest keyRequest = mediaDrm.getKeyRequest(
                    sessionId, pssh, "audio/mp4", MediaDrm.KEY_TYPE_OFFLINE, null);
            JSONObject json = new JSONObject();
            json.put("challenge", Base64.encodeToString(keyRequest.getData(), Base64.NO_WRAP));
            json.put("defaultUrl", keyRequest.getDefaultUrl());
            return json;
        }
    }

    /**
     * Run the standard Widevine provisioning round-trip against Google's
     * provisioning server (the device certificate is signed in the TEE).
     */
    private JSONObject provision() throws Exception {
        MediaDrm.ProvisionRequest request = mediaDrm.getProvisionRequest();
        String url = request.getDefaultUrl();
        // Widevine provisioning is a signed message: getData() is the base64
        // text of the request and must be wrapped in a JSON object. The CDM
        // expects the server's raw JSON answer ({"signedResponse": ...}) back
        // unchanged; it extracts and verifies the signed message itself.
        String body = new JSONObject().put("signedRequest",
                new String(request.getData(), "UTF-8")).toString();
        java.net.HttpURLConnection conn = (java.net.HttpURLConnection)
                new java.net.URL(url).openConnection();
        conn.setRequestMethod("POST");
        conn.setDoOutput(true);
        conn.setRequestProperty("Content-Type", "application/json");
        conn.setConnectTimeout(30000);
        conn.setReadTimeout(60000);
        java.io.OutputStream os = conn.getOutputStream();
        os.write(body.getBytes("UTF-8"));
        os.close();
        int code = conn.getResponseCode();
        java.io.InputStream is = code >= 400 ? conn.getErrorStream() : conn.getInputStream();
        java.io.ByteArrayOutputStream raw = new java.io.ByteArrayOutputStream();
        byte[] buf = new byte[8192];
        int n;
        while ((n = is.read(buf)) > 0) {
            raw.write(buf, 0, n);
        }
        is.close();
        if (code >= 400) {
            throw new IllegalStateException("provisioning server returned HTTP " + code
                    + ": " + raw.toString("UTF-8").substring(0, Math.min(300, raw.size())));
        }
        byte[] responseBytes = raw.toByteArray();
        mediaDrm.provideProvisionResponse(responseBytes);
        JSONObject json = new JSONObject();
        json.put("provisioned", true);
        json.put("url", url);
        json.put("requestBytes", body.length());
        json.put("responseBytes", responseBytes.length);
        return json;
    }

    private JSONObject response(JSONObject req) throws Exception {
        byte[] resp = Base64.decode(req.getString("response"), Base64.DEFAULT);
        synchronized (drmLock) {
            if (sessionId == null) {
                throw new IllegalStateException("no open session");
            }
            byte[] result = mediaDrm.provideKeyResponse(sessionId, resp);
            HashMap<String, String> status = mediaDrm.queryKeyStatus(sessionId);
            JSONObject statusJson = new JSONObject();
            for (String key : status.keySet()) {
                statusJson.put(key, status.get(key));
            }
            JSONObject json = new JSONObject();
            json.put("result", result == null ? JSONObject.NULL
                    : Base64.encodeToString(result, Base64.NO_WRAP));
            json.put("keyStatus", statusJson);
            return json;
        }
    }

    private JSONObject close() throws Exception {
        synchronized (drmLock) {
            if (sessionId != null) {
                mediaDrm.closeSession(sessionId);
                sessionId = null;
            }
        }
        return new JSONObject().put("closed", true);
    }

    // ---------------------------------------------------------------- decrypt

    /**
     * Decrypt a CENC file that lives on the phone and append the plaintext to
     * an output file. The samples of a fragmented MP4 are not contiguous, so
     * the host supplies the layout as [fileOffset, frameCount] runs. The IVs of
     * this content form one continuous AES-CTR counter, so a chunk starting at
     * frame f uses IV0 + f * frameSize/16.
     */
    private JSONObject decrypt(JSONObject req, BufferedWriter out, int id) throws Exception {
        final String path = req.getString("path");
        final String outPath = req.getString("output");
        final byte[] keyId = hex(req.getString("keyId"));
        final String iv0Hex = req.getString("iv0");
        final int frameSize = req.getInt("frameSize");
        final long startFrame = req.optLong("startFrame", 0);
        final int chunkFrames = Math.max(1, req.optInt("chunkFrames", 10));
        final boolean verifySync = req.optBoolean("verifySync", true);
        final int maxInput = req.optInt("maxInput", 65536);
        final int chunk = frameSize * chunkFrames;
        JSONArray runsIn = req.getJSONArray("runs");
        long endFrame = startFrame + req.getLong("frameCount");

        long t0 = SystemClock.elapsedRealtime();
        long frames = 0, errors = 0, syncOk = 0, syncBad = 0, bytes = 0;
        String lastError = "";
        MediaCodec codec = null;
        MediaCrypto crypto = null;
        RandomAccessFile in = new RandomAccessFile(path, "r");
        FileOutputStream fout = new FileOutputStream(outPath, true);
        try {
            synchronized (drmLock) {
                if (sessionId == null) {
                    throw new IllegalStateException("no licensed MediaDrm session");
                }
                crypto = new MediaCrypto(WIDEVINE_UUID, sessionId);
            }
            byte[] buf = new byte[chunk];
            long g = 0;
            long lastReport = t0;
            for (int r = 0; r < runsIn.length() && g < endFrame; r++) {
                JSONArray run = runsIn.getJSONArray(r);
                long runOff = run.getLong(0);
                long runFrames = run.getLong(1);
                long k = 0;
                while (k < runFrames && g < endFrame) {
                    int n = (int) Math.min(chunkFrames, Math.min(runFrames - k, endFrame - g));
                    if (g + n > startFrame) {
                        int skip = (int) Math.max(0, startFrame - g);
                        int len = (n - skip) * frameSize;
                        in.seek(runOff + (k + skip) * frameSize);
                        in.readFully(buf, 0, len);
                        byte[] cipher = Arrays.copyOf(buf, len);
                        byte[] iv = addBlocks(iv0Hex, (g + skip) * (frameSize / 16));
                        if (codec == null) {
                            codec = openCodec(crypto, Math.max(maxInput, chunk + 4096));
                        }
                        boolean ok = false;
                        for (int attempt = 0; attempt < 2 && !ok; attempt++) {
                            try {
                                byte[] plain = decryptChunk(codec, keyId, iv, cipher, (int) (g % 100000));
                                int bad = 0;
                                if (verifySync) {
                                    for (int q = 0; q < plain.length; q += frameSize) {
                                        if ((plain[q] & 0xff) == 0x0b && (plain[q + 1] & 0xff) == 0x77) {
                                            syncOk++;
                                        } else {
                                            syncBad++;
                                            bad++;
                                        }
                                    }
                                }
                                if (bad == 0 || attempt == 1) {
                                    fout.write(plain);
                                    bytes += plain.length;
                                    ok = true;
                                } else {
                                    throw new IllegalStateException(bad + "/" + (plain.length / frameSize)
                                            + " frames lack the E-AC-3 syncword");
                                }
                            } catch (Exception e) {
                                errors++;
                                lastError = e.toString();
                                Log.e(TAG, "decrypt frame " + g + ": " + lastError);
                                try {
                                    codec.stop();
                                } catch (Exception ignored) {
                                }
                                codec.release();
                                codec = null;
                                if (errors > 50) {
                                    throw new IllegalStateException("too many errors, last: " + lastError);
                                }
                            }
                        }
                    }
                    frames += n;
                    g += n;
                    k += n;
                    long now = SystemClock.elapsedRealtime();
                    if (out != null && (now - lastReport > 1000 || g >= endFrame)) {
                        lastReport = now;
                        JSONObject ev = new JSONObject();
                        ev.put("event", "progress");
                        ev.put("id", id);
                        ev.put("frames", Math.max(0, frames - Math.min(frames, startFrame)));
                        ev.put("total", endFrame - startFrame);
                        ev.put("syncOk", syncOk);
                        ev.put("syncBad", syncBad);
                        ev.put("errors", errors);
                        send(out, ev);
                    }
                }
            }
        } finally {
            if (codec != null) {
                try {
                    codec.stop();
                } catch (Exception ignored) {
                }
                codec.release();
            }
            if (crypto != null) {
                crypto.release();
            }
            fout.close();
            in.close();
        }
        return new JSONObject()
                .put("startFrame", startFrame)
                .put("frames", Math.max(0, frames - Math.min(frames, startFrame)))
                .put("bytes", bytes)
                .put("syncOk", syncOk)
                .put("syncBad", syncBad)
                .put("errors", errors)
                .put("lastError", lastError)
                .put("elapsedMs", SystemClock.elapsedRealtime() - t0);
    }

    private MediaCodec openCodec(MediaCrypto crypto, int maxInput) throws Exception {
        android.media.MediaFormat format = android.media.MediaFormat.createAudioFormat(
                PASSTHROUGH_MIME, 48000, 2);
        format.setInteger(android.media.MediaFormat.KEY_MAX_INPUT_SIZE, maxInput);
        MediaCodec codec = MediaCodec.createByCodecName(PASSTHROUGH_CODEC);
        codec.configure(format, null, crypto, 0);
        codec.start();
        return codec;
    }

    /**
     * Queue one encrypted chunk and collect the passthrough decoder's output.
     * Output-driven: polling dequeueInputBuffer while waiting would consume the
     * remaining input buffers and stall the codec.
     */
    private byte[] decryptChunk(MediaCodec codec, byte[] keyId, byte[] iv, byte[] data,
            int pts) throws Exception {
        int idx = codec.dequeueInputBuffer(10000);
        if (idx < 0) {
            throw new IllegalStateException("no input buffer within 10s");
        }
        ByteBuffer inBuf = codec.getInputBuffer(idx);
        inBuf.clear();
        inBuf.put(data);
        MediaCodec.CryptoInfo ci = new MediaCodec.CryptoInfo();
        ci.set(1, new int[] {0}, new int[] {data.length}, keyId, iv, 1 /* MODE_AES_CTR */);
        codec.queueSecureInputBuffer(idx, 0, ci, (long) pts, 0);

        java.io.ByteArrayOutputStream sink = new java.io.ByteArrayOutputStream();
        MediaCodec.BufferInfo info = new MediaCodec.BufferInfo();
        long deadline = SystemClock.elapsedRealtime() + 10000;
        while (sink.size() < data.length) {
            long left = deadline - SystemClock.elapsedRealtime();
            if (left <= 0) {
                throw new IllegalStateException("plaintext not emitted within 10s (got "
                        + sink.size() + " of " + data.length + ")");
            }
            int oi = codec.dequeueOutputBuffer(info, Math.min(left, 100));
            if (oi < 0) {
                continue;
            }
            if (info.size > 0) {
                ByteBuffer ob = codec.getOutputBuffer(oi);
                ob.position(info.offset);
                ob.limit(info.offset + info.size);
                byte[] piece = new byte[info.size];
                ob.get(piece);
                sink.write(piece);
            }
            codec.releaseOutputBuffer(oi, false);
        }
        byte[] plain = sink.toByteArray();
        if (plain.length != data.length) {
            throw new IllegalStateException("plaintext size " + plain.length + " != " + data.length);
        }
        return plain;
    }

    // ---------------------------------------------------------------- helpers

    private static void send(BufferedWriter out, JSONObject obj) throws Exception {
        out.write(obj.toString());
        out.write("\n");
        out.flush();
    }

    private static JSONObject ok(int id, JSONObject result) throws Exception {
        return new JSONObject().put("id", id).put("ok", true).put("result", result);
    }

    private static JSONObject err(int id, JSONObject detail) throws Exception {
        return new JSONObject().put("id", id).put("ok", false).put("error", detail);
    }

    private static byte[] hex(String h) {
        h = h.replace(":", "").replace("-", "").replace(" ", "");
        byte[] out = new byte[h.length() / 2];
        for (int i = 0; i < out.length; i++) {
            out[i] = (byte) Integer.parseInt(h.substring(2 * i, 2 * i + 2), 16);
        }
        return out;
    }

    /** Add a block count to a 128-bit big-endian IV given as 32 hex chars. */
    private static byte[] addBlocks(String ivHex, long blocks) {
        BigInteger v = new BigInteger(ivHex, 16).add(java.math.BigInteger.valueOf(blocks));
        byte[] raw = v.toByteArray();
        byte[] out = new byte[16];
        int start = 0;
        if (raw.length > 1 && raw[0] == 0) {
            start = 1;
        }
        int copy = Math.min(16, raw.length - start);
        System.arraycopy(raw, start, out, 16 - copy, copy);
        return out;
    }
}
