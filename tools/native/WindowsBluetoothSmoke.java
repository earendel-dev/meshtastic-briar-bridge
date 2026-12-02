/* SPDX-License-Identifier: GPL-3.0-or-later */
package org.briarproject.bramble.plugin.bluetooth;

import java.util.Arrays;
import java.util.UUID;

/** Exercise the real Windows ABI and SDP listener lifecycle without connecting to another device. */
public final class WindowsBluetoothSmoke {
    /** Check packed SDK offsets and create/withdraw fresh native Bluetooth services repeatedly. */
    public static void main(String[] args) throws Exception {
        com.sun.jna.NativeLibrary winsock = com.sun.jna.NativeLibrary.getInstance(
            System.getenv("SystemRoot") + "\\System32\\Ws2_32.dll");
        byte[] expected = new byte[]{0x33, 0x22, 0x11, 0, 0x55, 0x44, 0x77, 0x66,
            (byte)0x88, (byte)0x99, (byte)0xaa, (byte)0xbb, (byte)0xcc, (byte)0xdd, (byte)0xee, (byte)0xff};
        if (!Arrays.equals(expected, WindowsBluetoothSockets.guid("00112233-4455-6677-8899-aabbccddeeff")))
            throw new AssertionError("GUID layout");
        com.sun.jna.Memory address = WindowsBluetoothSockets.address(0x112233445566L, null, -1);
        if (address.size() != 30 || address.getLong(2) != 0x112233445566L || address.getInt(26) != -1)
            throw new AssertionError("SOCKADDR_BTH layout");
        if (WindowsBluetoothSockets.localAddress() == 0) {
            System.out.println("{\"abi\":true,\"adapter\":false,\"sdp_test\":\"not_run\"}");
            return;
        }
        winsock.getFunction("listen").invokeInt(new Object[]{new com.sun.jna.Pointer(-1L), 1});
        if (com.sun.jna.Native.getLastError() != 10038) throw new AssertionError("Saved Winsock error lost");
        for (int index = 0; index < 12; index++) {
            WindowsBluetoothSockets.Server server = new WindowsBluetoothSockets.Server(UUID.randomUUID().toString());
            Thread accepted = new Thread(() -> {
                try { server.accept().close(); } catch (java.io.IOException expectedClose) { }
            });
            accepted.start();
            if (index == 0) {
                Thread.sleep(750);
                if (!accepted.isAlive()) throw new AssertionError("Idle accept treated WOULD_BLOCK as failure");
            }
            server.close();
            accepted.join(2000);
            if (accepted.isAlive()) throw new AssertionError("Cancelled accept did not drain");
            server.close();
        }
        System.out.println("{\"abi\":true,\"adapter\":true,\"sdp_register_delete\":12,\"idle_accept\":true,\"cancelled_accept\":true,\"winsock_error_preserved\":true}");
    }
}
