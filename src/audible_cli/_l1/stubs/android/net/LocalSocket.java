package android.net;

import java.io.IOException;
import java.io.InputStream;
import java.io.OutputStream;

/** Compile-time stand-in for the framework class. */
public class LocalSocket {
    public InputStream getInputStream() throws IOException { return null; }

    public OutputStream getOutputStream() throws IOException { return null; }

    public void close() throws IOException {}
}
