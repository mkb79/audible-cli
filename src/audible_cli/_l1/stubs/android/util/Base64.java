package android.util;

/** Compile-time stand-in for the framework class; flags mirror the Android API. */
public class Base64 {
    public static final int DEFAULT = 0;
    public static final int NO_WRAP = 2;
    public static final int CRLF = 4;
    public static final int URL_SAFE = 8;

    public static byte[] decode(String str, int flags) { return null; }

    public static String encodeToString(byte[] input, int flags) { return null; }
}
