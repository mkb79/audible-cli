package android.media;

import java.util.UUID;

/** Compile-time stand-in for the framework class; signatures mirror the Android API. */
public class MediaCrypto {
    public MediaCrypto(UUID uuid, byte[] sessionId) throws MediaCryptoException {}

    public static final boolean isCryptoSchemeSupported(UUID uuid) { return false; }

    public final boolean requiresSecureDecoderComponent(String mime) { return false; }

    public final void release() {}
}
