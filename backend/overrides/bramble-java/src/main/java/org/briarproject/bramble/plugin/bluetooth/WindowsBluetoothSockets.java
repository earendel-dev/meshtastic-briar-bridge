/* SPDX-License-Identifier: GPL-3.0-or-later */
package org.briarproject.bramble.plugin.bluetooth;

import com.sun.jna.Memory;
import com.sun.jna.Native;
import com.sun.jna.NativeLibrary;
import com.sun.jna.Pointer;
import java.io.Closeable;
import java.io.File;
import java.io.DataInputStream;
import java.io.DataOutputStream;
import java.io.IOException;
import java.io.InputStream;
import java.io.OutputStream;
import java.net.SocketTimeoutException;
import java.nio.ByteBuffer;
import java.nio.ByteOrder;
import java.util.ArrayList;
import java.util.List;
import java.util.UUID;
import javax.microedition.io.StreamConnection;

/** Windows x64 RFCOMM streams; Briar retains all contact authentication and encryption. */
public final class WindowsBluetoothSockets {
    private static final int WOULD_BLOCK = 10035;
    private static final int AF_BTH = 32;
    private static final int SOCKADDR_SIZE = 30; // ws2bth.h explicitly uses pack(1).

    /** Load only Windows system libraries; no downloaded Bluetooth DLL is involved. */
    private static class Api {
        static final NativeLibrary WS = systemLibrary("Ws2_32.dll");
        static final NativeLibrary BT = systemLibrary("bthprops.cpl");
        static final NativeLibrary KERNEL = systemLibrary("kernel32.dll");
        static final boolean READY = startup();

        /** Resolve a system DLL by absolute path, including the non-DLL Bluetooth extension. */
        private static NativeLibrary systemLibrary(String name) {
            String root = System.getenv("SystemRoot");
            if (root == null) throw new IllegalStateException("Windows directory unavailable");
            return NativeLibrary.getInstance(new File(new File(root, "System32"), name).getAbsolutePath());
        }

        /** Initialize process Winsock once, independently of any account or peer. */
        private static boolean startup() {
            if (Native.POINTER_SIZE != 8) throw new IllegalStateException("Windows x64 required");
            Memory data = new Memory(512);
            if (WS.getFunction("WSAStartup").invokeInt(new Object[]{0x202, data}) != 0)
                throw new IllegalStateException("Winsock unavailable");
            return true;
        }
    }

    /** Prevent creation of a second socket ownership facade. */
    private WindowsBluetoothSockets() {}

    /** Create a fixed anonymous native error without peer identifiers or message data. */
    private static IOException error() {
        int code = Native.getLastError();
        return new IOException("Windows Bluetooth error " + code);
    }

    /** Encode a Microsoft GUID with little-endian scalar fields and network-order tail. */
    static byte[] guid(String text) {
        UUID value = UUID.fromString(text);
        long most = value.getMostSignificantBits();
        return ByteBuffer.allocate(16).order(ByteOrder.LITTLE_ENDIAN)
            .putInt((int)(most >>> 32)).putShort((short)(most >>> 16)).putShort((short)most)
            .order(ByteOrder.BIG_ENDIAN).putLong(value.getLeastSignificantBits()).array();
    }

    /** Build the packed SOCKADDR_BTH layout from the Windows SDK, not a padded Java structure. */
    static Memory address(long mac, String uuid, int channel) {
        Memory result = new Memory(SOCKADDR_SIZE);
        result.clear();
        result.setShort(0, (short)AF_BTH);
        result.setLong(2, mac);
        if (uuid != null) result.write(10, guid(uuid), 0, 16);
        result.setInt(26, channel);
        return result;
    }

    /** Enumerate a local radio without modifying discovery, pairing or system power settings. */
    static long localAddress() throws IOException {
        Memory params = new Memory(4), handle = new Memory(8);
        params.setInt(0, 4);
        handle.clear();
        Pointer find = Api.BT.getFunction("BluetoothFindFirstRadio").invokePointer(new Object[]{params, handle});
        if (find == null) return 0;
        Pointer radio = handle.getPointer(0);
        try {
            Memory info = new Memory(520);
            info.clear();
            info.setInt(0, 520);
            int result = Api.BT.getFunction("BluetoothGetRadioInfo").invokeInt(new Object[]{radio, info});
            if (result != 0) throw new IOException("Bluetooth radio unavailable");
            return info.getLong(8) & 0xffffffffffffL;
        } finally {
            Api.KERNEL.getFunction("CloseHandle").invokeInt(new Object[]{radio});
            Api.BT.getFunction("BluetoothFindRadioClose").invokeInt(new Object[]{find});
        }
    }

    /** Perform a bounded inquiry only for an explicitly requested nearby setup session. */
    static List<Long> knownDevices() throws IOException {
        List<Long> result = new ArrayList<>();
        Memory params = new Memory(40), info = new Memory(560);
        params.clear();
        params.setInt(0, 40);
        for (int offset : new int[]{4, 8, 12, 16}) params.setInt(offset, 1);
        params.setInt(20, 1);
        params.setByte(24, (byte)4); // Four 1.28-second inquiry periods.
        info.clear();
        info.setInt(0, 560);
        Pointer find = Api.BT.getFunction("BluetoothFindFirstDevice").invokePointer(new Object[]{params, info});
        if (find == null) return result;
        try {
            do {
                long value = info.getLong(8) & 0xffffffffffffL;
                if (value != 0 && !result.contains(value)) result.add(value);
                info.setInt(0, 560);
            } while (result.size() < 64 && Api.BT.getFunction("BluetoothFindNextDevice")
                .invokeInt(new Object[]{find, info}) != 0);
        } finally {
            Api.BT.getFunction("BluetoothFindDeviceClose").invokeInt(new Object[]{find});
        }
        return result;
    }

    /** Own one nonblocking native socket, deferring handle reuse until outstanding calls drain. */
    static class Socket implements Closeable {
        private final Pointer handle;
        private boolean closed;
        private int users;
        Runnable onClose = () -> {};

        /** Create an RFCOMM socket with bounded, cancellable select-based operations. */
        Socket() throws IOException {
            this(Api.WS.getFunction("socket").invokePointer(new Object[]{AF_BTH, 1, 3}));
        }

        /** Adopt an accepted handle and apply nonblocking mode before publishing it. */
        Socket(Pointer value) throws IOException {
            if (value == null || Pointer.nativeValue(value) == -1L) throw error();
            handle = value;
            Memory one = new Memory(4);
            one.setInt(0, 1);
            if (Api.WS.getFunction("ioctlsocket").invokeInt(new Object[]{handle, 0x8004667e, one}) != 0) {
                IOException failure = error();
                Api.WS.getFunction("closesocket").invokeInt(new Object[]{handle});
                throw failure;
            }
        }

        /** Retain the handle until the caller has finished its native operation. */
        synchronized Pointer acquire() throws IOException {
            if (closed) throw new IOException("Bluetooth socket closed");
            users++;
            return handle;
        }

        /** Release one operation and close the native handle exactly once after terminal close. */
        synchronized void release() {
            if (--users == 0 && closed) Api.WS.getFunction("closesocket").invokeInt(new Object[]{handle});
        }

        /** Reject operations after close without holding a monitor across network calls. */
        synchronized void checkOpen() throws IOException {
            if (closed || Thread.currentThread().isInterrupted()) throw new IOException("Bluetooth operation cancelled");
        }

        /** Interrupt streams immediately; every polling wait is capped at 200 milliseconds. */
        @Override public synchronized void close() {
            if (closed) return;
            closed = true;
            onClose.run();
            Api.WS.getFunction("shutdown").invokeInt(new Object[]{handle, 2});
            if (users == 0) Api.WS.getFunction("closesocket").invokeInt(new Object[]{handle});
        }

        /** Wait once for read/write readiness with ABI-correct Windows fd_set and timeval. */
        void waitReady(Pointer socket, boolean writing) throws IOException {
            checkOpen();
            Memory set = new Memory(520), timeout = new Memory(8);
            set.clear();
            set.setInt(0, 1);
            set.setPointer(8, socket);
            timeout.setInt(0, 0);
            timeout.setInt(4, 200000);
            if (Api.WS.getFunction("select").invokeInt(new Object[]{0,
                    writing ? null : set, writing ? set : null, null, timeout}) < 0) throw error();
            checkOpen();
        }

        /** Resolve the authenticated contact's service UUID through Windows SDP and connect. */
        void connect(long mac, String uuid) throws IOException {
            Pointer socket = acquire();
            try {
                Memory target = address(mac, uuid, 0);
                int result = Api.WS.getFunction("connect").invokeInt(new Object[]{socket, target, SOCKADDR_SIZE});
                if (result == 0) return;
                int code = Native.getLastError();
                if (code != WOULD_BLOCK && code != 10036) throw new IOException("Bluetooth connect error " + code);
                long deadline = System.nanoTime() + 20_000_000_000L;
                while (System.nanoTime() < deadline) {
                    checkOpen();
                    Memory write = new Memory(520), except = new Memory(520), timeout = new Memory(8);
                    write.clear(); except.clear(); timeout.clear();
                    write.setInt(0, 1); write.setPointer(8, socket);
                    except.setInt(0, 1); except.setPointer(8, socket);
                    timeout.setInt(4, 200000);
                    int ready = Api.WS.getFunction("select").invokeInt(new Object[]{0, null, write, except, timeout});
                    if (ready < 0) throw error();
                    if (ready == 0) continue;
                    Memory value = new Memory(4), size = new Memory(4);
                    size.setInt(0, 4);
                    if (Api.WS.getFunction("getsockopt").invokeInt(new Object[]{socket, 0xffff, 0x1007, value, size}) != 0) throw error();
                    if (value.getInt(0) != 0) throw new IOException("Bluetooth connect error " + value.getInt(0));
                    return;
                }
                throw new SocketTimeoutException("Bluetooth connection timed out");
            } finally { release(); }
        }

        /** Report queued bytes without consuming them, as Core's BQP role chooser requires. */
        int available() throws IOException {
            Pointer socket = acquire();
            try {
                checkOpen();
                Memory count = new Memory(4);
                if (Api.WS.getFunction("ioctlsocket").invokeInt(
                        new Object[]{socket, 0x4004667f, count}) != 0) throw error(); // FIONREAD
                return (int)Math.min(Integer.MAX_VALUE, Integer.toUnsignedLong(count.getInt(0)));
            } finally { release(); }
        }

        /** Read one bounded chunk without spinning on a nonblocking socket. */
        int read(byte[] bytes, int offset, int length) throws IOException {
            if (offset < 0 || length < 0 || offset > bytes.length - length) throw new IndexOutOfBoundsException();
            if (length == 0) return 0;
            Pointer socket = acquire();
            try {
                Memory buffer = new Memory(Math.min(length, 16384));
                while (true) {
                    waitReady(socket, false);
                    int count = Api.WS.getFunction("recv").invokeInt(new Object[]{socket, buffer, (int)buffer.size(), 0});
                    if (count == 0) return -1;
                    if (count > 0) { buffer.read(0, bytes, offset, count); return count; }
                    if (Native.getLastError() != WOULD_BLOCK) throw error();
                }
            } finally { release(); }
        }

        /** Handle partial sends, enforce a finite stall deadline and observe close promptly. */
        void write(byte[] bytes, int offset, int length) throws IOException {
            if (offset < 0 || length < 0 || offset > bytes.length - length) throw new IndexOutOfBoundsException();
            Pointer socket = acquire();
            try {
                Memory buffer = new Memory(16384);
                long deadline = System.nanoTime() + 30_000_000_000L;
                while (length > 0) {
                    if (System.nanoTime() > deadline) throw new SocketTimeoutException("Bluetooth send timed out");
                    waitReady(socket, true);
                    int chunk = Math.min(length, 16384);
                    buffer.write(0, bytes, offset, chunk);
                    int sent = Api.WS.getFunction("send").invokeInt(new Object[]{socket, buffer, chunk, 0});
                    if (sent > 0) { offset += sent; length -= sent; deadline = System.nanoTime() + 30_000_000_000L; }
                    else if (sent == 0 || Native.getLastError() != WOULD_BLOCK) throw error();
                }
            } finally { release(); }
        }
    }

    /** Retain all native SDP references until deletion and listener shutdown finish. */
    static final class Server extends Socket {
        private final Memory query = new Memory(120), cs = new Memory(40), endpoint;
        private final Memory service = new Memory(16), name = new Memory(32);
        private boolean registered;

        /** Bind a dynamically assigned RFCOMM channel and register the Briar-owned service UUID. */
        Server(String uuid) throws IOException {
            super();
            endpoint = address(0, null, -1);
            Pointer socket = acquire();
            try {
                if (Api.WS.getFunction("bind").invokeInt(new Object[]{socket, endpoint, SOCKADDR_SIZE}) != 0) throw error();
                Memory size = new Memory(4); size.setInt(0, SOCKADDR_SIZE);
                if (Api.WS.getFunction("getsockname").invokeInt(new Object[]{socket, endpoint, size}) != 0) throw error();
                if (Api.WS.getFunction("listen").invokeInt(new Object[]{socket, 4}) != 0) throw error();
                query.clear(); cs.clear(); name.clear();
                name.setWideString(0, "Briar");
                service.write(0, guid(uuid), 0, 16);
                cs.setPointer(0, endpoint); cs.setInt(8, SOCKADDR_SIZE);
                cs.setInt(32, 1); cs.setInt(36, 3);
                query.setInt(0, 120); query.setPointer(8, name); query.setPointer(16, service);
                query.setInt(40, 16); query.setInt(88, 1); query.setPointer(96, cs);
                if (Api.WS.getFunction("WSASetServiceW").invokeInt(new Object[]{query, 0, 0}) != 0) throw error();
                registered = true;
            } catch (IOException error) { close(); throw error; }
            finally { release(); }
        }

        /** Accept without an uninterruptible blocking call or ownership of unrelated sockets. */
        Connection accept() throws IOException {
            Pointer socket = acquire();
            try {
                while (true) {
                    waitReady(socket, false);
                    Pointer accepted = Api.WS.getFunction("accept").invokePointer(new Object[]{socket, null, null});
                    if (accepted != null && Pointer.nativeValue(accepted) != -1L) return new Connection(new Socket(accepted));
                    if (Native.getLastError() != WOULD_BLOCK) throw error();
                }
            } catch (IOException error) {
                close();
                throw error;
            } finally { release(); }
        }

        /** Withdraw only this SDP record before releasing its RFCOMM listening channel. */
        @Override public synchronized void close() {
            if (registered) {
                Api.WS.getFunction("WSASetServiceW").invokeInt(new Object[]{query, 2, 0});
                registered = false;
            }
            super.close();
        }
    }

    /** Adapt Windows bytes to the existing Briar Java stream and timeout-monitor contract. */
    static final class Connection implements StreamConnection {
        final Socket socket;
        private final InputStream input = new InputStream() {
            /** Read one unsigned stream byte, preserving EOF. */
            @Override public int read() throws IOException {
                byte[] one = new byte[1];
                return read(one, 0, 1) == -1 ? -1 : one[0] & 255;
            }
            /** Let Core detect Alice's first BQP record while Windows is Bob. */
            @Override public int available() throws IOException { return socket.available(); }
            /** Delegate bounded reads to the owned RFCOMM socket. */
            @Override public int read(byte[] bytes, int offset, int length) throws IOException {
                return socket.read(bytes, offset, length);
            }
            /** Closing either stream terminates the whole duplex connection. */
            @Override public void close() { socket.close(); }
        };
        private final OutputStream output = new OutputStream() {
            /** Write exactly one byte. */
            @Override public void write(int value) throws IOException { write(new byte[]{(byte)value}, 0, 1); }
            /** Serialize sends so independent writes cannot interleave bytes. */
            @Override public synchronized void write(byte[] bytes, int offset, int length) throws IOException {
                socket.write(bytes, offset, length);
            }
            /** Closing either stream terminates the whole duplex connection. */
            @Override public void close() { socket.close(); }
        };

        /** Transfer ownership of one connected native socket to the Core stream adapter. */
        Connection(Socket value) { socket = value; }
        /** Return the sole input stream. */
        @Override public InputStream openInputStream() { return input; }
        /** Return the sole output stream. */
        @Override public OutputStream openOutputStream() { return output; }
        /** Wrap the same input stream without creating a second native reader. */
        @Override public DataInputStream openDataInputStream() { return new DataInputStream(input); }
        /** Wrap the same output stream without creating another native socket. */
        @Override public DataOutputStream openDataOutputStream() { return new DataOutputStream(output); }
        /** Release the whole owned connection exactly once. */
        @Override public void close() { socket.close(); }
    }
}
