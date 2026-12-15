/* SPDX-License-Identifier: GPL-3.0-or-later */
package org.briarproject.onionwrapper;

import java.io.ByteArrayInputStream;
import java.io.ByteArrayOutputStream;
import java.io.File;
import java.io.FileInputStream;
import java.io.IOException;
import java.io.InputStream;
import java.io.UncheckedIOException;
import java.nio.charset.StandardCharsets;
import java.util.List;
import java.util.concurrent.Executor;

/** Use reviewed replaceable Tor assets while retaining Briar's native protocol owner. */
public final class BridgeWindowsTorWrapper extends WindowsTorWrapper {
    private final long launchTime = System.currentTimeMillis();

    /** Register one wrapper after the parent has assigned the JVM's Windows job. */
    public BridgeWindowsTorWrapper(Executor io, Executor events, String architecture,
            File directory, int socksPort, int controlPort) {
        super(io, events, architecture, directory, socksPort, controlPort);
        BridgeTorRuntime.register(this);
    }

    /** Refresh public binary copies on a new backend launch, never while running. */
    @Override
    protected long getLastUpdateTime() {
        return launchTime;
    }

    /** Give the Windows process launcher an explicit executable suffix. */
    @Override
    protected File getTorExecutableFile() {
        return new File(torDirectory, "tor.exe");
    }

    /** Keep the PT command's ASCII executable name independent of profile paths. */
    @Override
    public File getLyrebirdExecutableFile() {
        return new File(torDirectory, "lyrebird.exe");
    }

    /** Read only the public component tree authenticated by the parent updater. */
    @Override
    protected InputStream getExecutableInputStream(String name) {
        String relative;
        if ("tor".equals(name)) relative = "tor/tor.exe";
        else if ("lyrebird".equals(name)) relative = "tor/pluggable_transports/lyrebird.exe";
        else throw new IllegalArgumentException("Unexpected executable resource");
        try {
            return new FileInputStream(new File(BridgeTorRuntime.resources(), relative));
        } catch (IOException error) {
            throw new UncheckedIOException(error);
        }
    }

    /** Correct PT command parsing and enable reviewed GeoIP/country preferences. */
    @Override
    protected void extract(InputStream input, File destination) throws IOException {
        if (!"torrc".equals(destination.getName())) {
            super.extract(input, destination);
            return;
        }
        ByteArrayOutputStream buffer = new ByteArrayOutputStream();
        byte[] chunk = new byte[1024];
        try (InputStream source = input) {
            int count;
            while ((count = source.read(chunk)) >= 0) {
                if (buffer.size() + count > 65536) throw new IOException("Tor config exceeds bound");
                buffer.write(chunk, 0, count);
            }
        }
        String config = new String(buffer.toByteArray(), StandardCharsets.UTF_8);
        config = config.replaceAll("(?m)^ClientTransportPlugin[^\\r\\n]*\\r?\\n", "");
        config = config.replaceAll("(?m)^GeoIP(?:v6)?File[^\\r\\n]*\\r?\\n", "");
        config += "ClientTransportPlugin obfs4,meek_lite,snowflake,webtunnel exec lyrebird.exe\n";
        config += "GeoIPFile " + quoted(new File(BridgeTorRuntime.resources(), "data/geoip")) + "\n";
        config += "GeoIPv6File " + quoted(new File(BridgeTorRuntime.resources(), "data/geoip6")) + "\n";
        config += "AvoidDiskWrites 1\nSafeLogging 1\nLog notice stdout\n";
        super.extract(new ByteArrayInputStream(config.getBytes(StandardCharsets.UTF_8)), destination);
    }

    /** Keep core network callbacks behind the latest explicit user permission. */
    @Override
    public void enableNetwork(boolean enabled) throws IOException {
        boolean permitted = enabled && BridgeTorRuntime.networkAllowed();
        if (permitted) applyBridgeChoice();
        super.enableNetwork(permitted);
    }

    /** Pause immediately without changing the core's stored onion identities. */
    void pauseNetwork() throws IOException {
        super.enableNetwork(false);
    }

    /** Replace automatic provider suggestions with the applied reviewed route. */
    @Override
    public void enableBridges(List<String> ignoredSuggestions) throws IOException {
        applyBridgeChoice();
    }

    /** Preserve explicit bridge selection when the core requests its direct policy. */
    @Override
    public void disableBridges() throws IOException {
        applyBridgeChoice();
    }

    /** Configure a direct route or validated PT lines through the existing controller. */
    private void applyBridgeChoice() throws IOException {
        if ("direct".equals(BridgeTorRuntime.mode())) super.disableBridges();
        else {
            List<String> lines = BridgeTorRuntime.bridgeLines();
            if (lines.isEmpty()) throw new IOException("No bridge line for selected transport");
            super.enableBridges(lines);
        }
    }

    /** Encode a native path for ordinary torrc path options, not PT argv parsing. */
    private static String quoted(File file) {
        return "\"" + file.getAbsolutePath().replace("\\", "\\\\").replace("\"", "\\\"") + "\"";
    }
}
