package android.os;

/** Compile-time stand-in for the framework class. */
public class Looper {
    public static void prepareMainLooper() {}

    public static Looper myLooper() { return null; }
}
