package android.net;

import java.io.IOException;

/** Compile-time stand-in for the framework class. */
public class LocalServerSocket {
    public LocalServerSocket(String name) throws IOException {}

    public LocalSocket accept() throws IOException { return null; }

    public void close() throws IOException {}
}
