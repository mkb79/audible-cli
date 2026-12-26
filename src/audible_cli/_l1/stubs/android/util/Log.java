package android.util;

/** Compile-time stand-in for the framework class. */
public class Log {
    public static int i(String tag, String msg) { return 0; }
    public static int w(String tag, String msg) { return 0; }
    public static int e(String tag, String msg) { return 0; }
    public static int e(String tag, String msg, Throwable tr) { return 0; }
    public static String getStackTraceString(Throwable tr) { return null; }
}
