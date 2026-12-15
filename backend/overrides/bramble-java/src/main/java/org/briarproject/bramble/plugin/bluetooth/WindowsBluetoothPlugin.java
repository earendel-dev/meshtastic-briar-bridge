/* SPDX-License-Identifier: GPL-3.0-or-later */
package org.briarproject.bramble.plugin.bluetooth;

import java.io.IOException;
import java.security.SecureRandom;
import java.util.Locale;
import java.util.Set;
import java.util.concurrent.ConcurrentHashMap;
import java.util.concurrent.Executor;
import java.util.concurrent.Executors;
import java.util.concurrent.ScheduledExecutorService;
import java.util.concurrent.TimeUnit;
import org.briarproject.bramble.api.event.Event;
import org.briarproject.bramble.api.plugin.Backoff;
import org.briarproject.bramble.api.plugin.PluginCallback;
import org.briarproject.bramble.api.plugin.PluginException;
import org.briarproject.bramble.api.plugin.duplex.DuplexTransportConnection;
import org.briarproject.bramble.api.settings.event.SettingsUpdatedEvent;
import javax.microedition.io.StreamConnection;
import static org.briarproject.bramble.api.plugin.BluetoothConstants.ID;
import static org.briarproject.bramble.api.plugin.Plugin.PREF_PLUGIN_ENABLE;
import static org.briarproject.bramble.util.StringUtils.isValidMac;

/** Briar's stock Bluetooth synchronization over owned Microsoft RFCOMM sockets. */
public final class WindowsBluetoothPlugin extends
        AbstractBluetoothPlugin<StreamConnection, WindowsBluetoothSockets.Server> {
    private final Set<WindowsBluetoothSockets.Socket> sockets = ConcurrentHashMap.newKeySet();
    private volatile boolean permitted, stopped, cancelDiscovery;
    private volatile long localAddress;
    private volatile String hardwareStatus = "CHECKING";
    private volatile String lastFailure = "";
    private volatile WindowsBluetoothSockets.Socket discoverySocket;
    private ScheduledExecutorService monitor;
    private final PluginCallback callback;

    /** Reuse Briar's connection limits, polling, payload descriptors and encrypted streams. */
    WindowsBluetoothPlugin(BluetoothConnectionLimiter limiter,
            BluetoothConnectionFactory<StreamConnection> factory, Executor io, Executor wakeful,
            SecureRandom random, Backoff backoff, PluginCallback callback, long latency, int idle) {
        super(limiter, factory, io, wakeful, random, backoff, callback, latency, idle);
        this.callback = callback;
        permitted = callback.getSettings().getBoolean(PREF_PLUGIN_ENABLE, true);
    }

    /** Expose an anonymous observed adapter condition, independently from user permission. */
    public String getHardwareStatus() { return hardwareStatus; }

    /** Return a fixed diagnostic code without MAC addresses or remote display names. */
    public String getLastFailure() { return lastFailure; }

    /** Treat a missing or switched-off adapter as inactive, without aborting LAN/Tor startup. */
    @Override void initialiseAdapter() {
        try {
            localAddress = WindowsBluetoothSockets.localAddress();
            hardwareStatus = localAddress == 0 ? "NO_POWERED_ADAPTER" : "READY";
        } catch (IOException | LinkageError | RuntimeException error) {
            localAddress = 0;
            hardwareStatus = "ADAPTER_UNAVAILABLE";
        }
    }

    /** Observe adapter changes without changing Windows discoverability or pairing settings. */
    @Override public void start() throws PluginException {
        permitted = callback.getSettings().getBoolean(PREF_PLUGIN_ENABLE, true);
        super.start();
        monitor = Executors.newSingleThreadScheduledExecutor(task -> {
            Thread thread = new Thread(task, "briar-windows-bluetooth");
            thread.setDaemon(true);
            return thread;
        });
        monitor.scheduleWithFixedDelay(() -> {
            if (stopped || !permitted) return;
            long before = localAddress;
            initialiseAdapter();
            if (localAddress == 0 && before != 0) {
                closeOwned();
                onAdapterDisabled();
            } else if (localAddress != 0 && (before != localAddress || getState() == State.INACTIVE)) {
                if (before != 0 && before != localAddress) { closeOwned(); onAdapterDisabled(); }
                onAdapterEnabled();
            }
        }, 2, 3, TimeUnit.SECONDS);
    }

    /** A user-disabled transport may not open sockets while native settings callbacks drain. */
    @Override boolean isAdapterEnabled() { return permitted && !stopped && localAddress != 0; }

    /** Return Core's canonical MAC notation only to its encrypted transport property store. */
    @Override String getBluetoothAddress() {
        if (localAddress == 0) return null;
        return String.format(Locale.ROOT, "%012X", localAddress).replaceAll("(..)(?!$)", "$1:");
    }

    /** Track listeners, pending connects and established streams in the same cancellation scope. */
    private <T extends WindowsBluetoothSockets.Socket> T own(T socket) throws IOException {
        socket.onClose = () -> sockets.remove(socket);
        sockets.add(socket);
        if (!isAdapterEnabled()) { socket.close(); throw new IOException("Bluetooth disabled"); }
        return socket;
    }

    /** Bind and advertise only a UUID owned by Briar's native plugin or key-agreement task. */
    @Override WindowsBluetoothSockets.Server openServerSocket(String uuid) throws IOException {
        try {
            WindowsBluetoothSockets.Server server = own(new WindowsBluetoothSockets.Server(uuid));
            lastFailure = "";
            return server;
        } catch (IOException error) {
            String message = error.getMessage();
            if ("Bluetooth disabled".equals(message)) lastFailure = "permission_changed";
            else if (message != null && message.matches("Windows Bluetooth error [0-9]{1,5}"))
                lastFailure = "winsock_" + message.substring(message.lastIndexOf(' ') + 1);
            else lastFailure = "listener_failed";
            throw error;
        }
    }

    /** Close an optional Core listener without affecting another application or radio. */
    @Override void tryToClose(WindowsBluetoothSockets.Server socket) { if (socket != null) socket.close(); }

    /** Accept a native RFCOMM stream and transfer it to Briar's existing timeout adapter. */
    @Override DuplexTransportConnection acceptConnection(WindowsBluetoothSockets.Server server) throws IOException {
        WindowsBluetoothSockets.Connection connection = server.accept();
        try {
            own(connection.socket);
            return connectionFactory.wrapSocket(this, connection);
        } catch (IOException error) { connection.close(); throw error; }
    }

    /** Validate Core transport properties before any native Bluetooth lookup. */
    @Override boolean isValidAddress(String address) { return isValidMac(address); }

    /** Connect using the contact's authenticated UUID and MAC, not a nickname or generic SPP port. */
    @Override DuplexTransportConnection connectTo(String address, String uuid) throws IOException {
        return connectAddress(address, uuid, false);
    }

    /** Scope setup connection cancellation independently from existing contact streams. */
    private DuplexTransportConnection connectAddress(String address, String uuid, boolean discovery) throws IOException {
        if (!isValidAddress(address)) throw new IOException("Invalid Bluetooth address");
        WindowsBluetoothSockets.Socket socket = own(new WindowsBluetoothSockets.Socket());
        if (discovery) discoverySocket = socket;
        try {
            if (discovery && cancelDiscovery) throw new IOException("Bluetooth setup cancelled");
            socket.connect(Long.parseLong(address.replace(":", ""), 16), uuid);
            if (!isAdapterEnabled() || (discovery && cancelDiscovery)) throw new IOException("Bluetooth disabled");
            lastFailure = "";
            return connectionFactory.wrapSocket(this, new WindowsBluetoothSockets.Connection(socket));
        } catch (IOException | RuntimeException error) { lastFailure = "connect_failed"; socket.close(); throw error; }
        finally { if (discovery) discoverySocket = null; }
    }

    /** Probe nearby Windows devices only during explicit native contact setup. */
    @Override DuplexTransportConnection discoverAndConnect(String uuid) {
        if (!discoverSemaphore.tryAcquire()) return null;
        cancelDiscovery = false;
        try {
            for (long mac : WindowsBluetoothSockets.knownDevices()) {
                if (cancelDiscovery || !isAdapterEnabled()) return null;
                try {
                    String address = String.format(Locale.ROOT, "%012X", mac).replaceAll("(..)(?!$)", "$1:");
                    return connectAddress(address, uuid, true);
                } catch (IOException ignored) { /* A device without this session UUID is not a contact. */ }
            }
        } catch (IOException | RuntimeException ignored) {
            hardwareStatus = "DISCOVERY_UNAVAILABLE";
        } finally { discoverSemaphore.release(); }
        return null;
    }

    /** Cancel setup discovery without dropping unrelated established contact connections. */
    @Override public void stopDiscoverAndConnect() {
        cancelDiscovery = true;
        WindowsBluetoothSockets.Socket socket = discoverySocket;
        if (socket != null) socket.close();
    }

    /** Close owned streams immediately on user revocation, before asynchronous Core callbacks. */
    @Override public void eventOccurred(Event event) {
        if (event instanceof SettingsUpdatedEvent) {
            SettingsUpdatedEvent changed = (SettingsUpdatedEvent)event;
            if (changed.getNamespace().equals(ID.getString())) {
                permitted = changed.getSettings().getBoolean(PREF_PLUGIN_ENABLE, true);
                if (!permitted) { cancelDiscovery = true; closeOwned(); }
            }
        }
        super.eventOccurred(event);
    }

    /** Drain only sockets created by this plugin; repeated calls remain harmless. */
    private void closeOwned() { for (WindowsBluetoothSockets.Socket socket : sockets) socket.close(); }

    /** Cancel monitoring and connections before completing the native plugin lifecycle. */
    @Override public void stop() {
        stopped = true;
        cancelDiscovery = true;
        if (monitor != null) monitor.shutdownNow();
        closeOwned();
        super.stop();
    }
}
