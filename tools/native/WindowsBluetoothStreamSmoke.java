/* SPDX-License-Identifier: GPL-3.0-or-later */
package org.briarproject.bramble.plugin.bluetooth;

import com.sun.jna.Memory;
import com.sun.jna.Native;
import com.sun.jna.NativeLibrary;
import com.sun.jna.Pointer;
import java.io.IOException;
import java.io.InputStream;
import java.net.InetAddress;
import java.net.ServerSocket;
import java.util.Arrays;

/** Exercise Windows stream readiness with real Winsock bytes and no phone or radio traffic. */
public final class WindowsBluetoothStreamSmoke {
    /** Bound every wait independently of the native adapter's read deadline. */
    private static void awaitBytes(InputStream input, int expected) throws Exception {
        long deadline = System.nanoTime() + 2_000_000_000L;
        while (input.available() < expected && System.nanoTime() < deadline) Thread.sleep(10);
        if (input.available() != expected) throw new AssertionError("Queued bytes invisible to BQP");
    }

    /** The adapter accepts a Winsock stream handle; TCP loopback exercises the same native seam. */
    public static void main(String[] args) throws Exception {
        NativeLibrary ws = NativeLibrary.getInstance(System.getenv("SystemRoot") + "\\System32\\Ws2_32.dll");
        Memory startup = new Memory(512);
        if (ws.getFunction("WSAStartup").invokeInt(new Object[]{0x202, startup}) != 0)
            throw new AssertionError("Winsock startup");
        try (ServerSocket server = new ServerSocket(0, 1, InetAddress.getByName("127.0.0.1"))) {
            server.setSoTimeout(3000);
            Pointer handle = ws.getFunction("socket").invokePointer(new Object[]{2, 1, 6});
            if (handle == null || Pointer.nativeValue(handle) == -1L) throw new IOException("Test socket failed");
            try (WindowsBluetoothSockets.Socket socket = new WindowsBluetoothSockets.Socket(handle)) {
                WindowsBluetoothSockets.Connection connection = new WindowsBluetoothSockets.Connection(socket);
                Memory target = new Memory(16);
                target.clear();
                target.setShort(0, (short)2);
                int port = server.getLocalPort();
                target.setByte(2, (byte)(port >>> 8)); target.setByte(3, (byte)port);
                target.write(4, new byte[]{127, 0, 0, 1}, 0, 4);
                int result = ws.getFunction("connect").invokeInt(new Object[]{handle, target, 16});
                if (result != 0 && Native.getLastError() != 10035) throw new IOException("Test connect failed");
                try (java.net.Socket peer = server.accept()) {
                    peer.setSoTimeout(3000);
                    InputStream input = connection.openInputStream();
                    long before = System.nanoTime();
                    if (input.available() != 0 || System.nanoTime() - before > 500_000_000L)
                        throw new AssertionError("Idle available must return zero immediately");
                    byte[] bytes = new byte[8193];
                    for (int i = 0; i < bytes.length; i++) bytes[i] = (byte)i;
                    peer.getOutputStream().write(bytes);
                    awaitBytes(input, bytes.length);
                    // Core calls available repeatedly before selecting a readable BQP stream.
                    awaitBytes(input, bytes.length);
                    byte[] prefix = input.readNBytes(17);
                    if (!Arrays.equals(prefix, Arrays.copyOf(bytes, 17))) throw new AssertionError("Prefix changed");
                    awaitBytes(input, bytes.length - 17);
                    if (!Arrays.equals(input.readNBytes(bytes.length - 17), Arrays.copyOfRange(bytes, 17, bytes.length)))
                        throw new AssertionError("Payload changed");
                    awaitBytes(input, 0);
                    connection.openOutputStream().write(bytes);
                    if (!Arrays.equals(peer.getInputStream().readNBytes(bytes.length), bytes))
                        throw new AssertionError("Duplex payload changed");
                    connection.close();
                    try { input.available(); throw new AssertionError("Closed handle queried"); }
                    catch (IOException expected) { }
                }
            }
        }
        System.out.println("{\"winsock_stream\":true,\"idle_nonblocking\":true,\"bqp_readiness\":true,\"nonconsuming_available\":true,\"partial_read\":true,\"duplex_bytes\":true,\"closed_available\":true}");
    }
}
