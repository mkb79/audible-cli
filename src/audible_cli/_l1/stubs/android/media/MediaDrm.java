package android.media;

import java.util.HashMap;
import java.util.UUID;

/** Compile-time stand-in for the framework class; signatures mirror the Android API. */
public class MediaDrm {
    public static final int KEY_TYPE_STREAMING = 1;
    public static final int KEY_TYPE_OFFLINE = 2;
    public static final int KEY_TYPE_RELEASE = 3;

    public MediaDrm(UUID uuid) throws UnsupportedSchemeException {}

    public static final boolean isCryptoSchemeSupported(UUID uuid) { return false; }

    public byte[] openSession() throws NotProvisionedException, ResourceBusyException { return null; }

    public void closeSession(byte[] sessionId) {}

    public KeyRequest getKeyRequest(byte[] sessionId, byte[] initData, String mimeType,
            int keyType, HashMap<String, String> optionalParameters) throws NotProvisionedException { return null; }

    public byte[] provideKeyResponse(byte[] sessionId, byte[] response)
            throws NotProvisionedException, DeniedByServerException { return null; }

    public HashMap<String, String> queryKeyStatus(byte[] sessionId) { return null; }

    public ProvisionRequest getProvisionRequest() { return null; }

    public void provideProvisionResponse(byte[] response) throws DeniedByServerException {}

    public String getPropertyString(String propertyName) { return null; }

    public final void release() {}

    public static final class KeyRequest {
        public byte[] getData() { return null; }
        public String getDefaultUrl() { return null; }
    }

    public static final class ProvisionRequest {
        public byte[] getData() { return null; }
        public String getDefaultUrl() { return null; }
    }
}
