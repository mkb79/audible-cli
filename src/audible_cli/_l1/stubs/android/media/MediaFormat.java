package android.media;

/** Compile-time stand-in for the framework class; signatures mirror the Android API. */
public final class MediaFormat {
    public static final String KEY_MAX_INPUT_SIZE = "max-input-size";

    public static final MediaFormat createAudioFormat(String mime, int sampleRate, int channelCount) {
        return null;
    }

    public final void setInteger(String name, int value) {}
}
