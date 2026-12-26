package android.media;

import android.view.Surface;
import java.io.IOException;
import java.nio.ByteBuffer;

/** Compile-time stand-in for the framework class; signatures mirror the Android API. */
public class MediaCodec {
    public static MediaCodec createByCodecName(String name) throws IOException { return null; }

    public final void configure(MediaFormat format, Surface surface, MediaCrypto crypto, int flags) {}

    public final void start() {}

    public final void stop() {}

    public final void release() {}

    public final int dequeueInputBuffer(long timeoutUs) { return -1; }

    public final ByteBuffer getInputBuffer(int index) { return null; }

    public final void queueSecureInputBuffer(int index, int offset, CryptoInfo info,
            long presentationTimeUs, int flags) throws CryptoException {}

    public final int dequeueOutputBuffer(BufferInfo info, long timeoutUs) { return -1; }

    public final ByteBuffer getOutputBuffer(int index) { return null; }

    public final void releaseOutputBuffer(int index, boolean render) {}

    public static class CryptoException extends IllegalStateException {
        public CryptoException(int errorCode, String detailMessage) {}
    }

    public final static class BufferInfo {
        public int size;
        public int offset;
        public long presentationTimeUs;
        public int flags;
    }

    public final static class CryptoInfo {
        public byte[] key;
        public byte[] iv;
        public int mode;
        public int[] numBytesOfClearData;
        public int[] numBytesOfEncryptedData;
        public int numSubSamples;

        public void set(int numSubSamples, int[] numBytesOfClearData,
                int[] numBytesOfEncryptedData, byte[] key, byte[] iv, int mode) {}
    }
}
