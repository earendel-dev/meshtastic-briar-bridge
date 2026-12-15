/* SPDX-License-Identifier: GPL-3.0-or-later */
package org.briarproject.onionwrapper;

import java.io.File;
import java.io.IOException;
import java.util.ArrayList;
import java.util.Collections;
import java.util.HashMap;
import java.util.List;
import java.util.Map;

/** Per-process integration scope for one native Briar account and its Tor wrapper. */
public final class BridgeTorRuntime {
    private static volatile File resourceRoot;
    private static volatile String mode = "direct";
    private static volatile List<String> custom = Collections.emptyList();
    private static volatile Map<String, List<String>> defaults = Collections.emptyMap();
    private static volatile BridgeWindowsTorWrapper wrapper;
    private static volatile boolean networkAllowed;
    private static volatile boolean internetAllowed = true;
    private static long epoch;

    /** Prevent construction of an additional process-global ownership scope. */
    private BridgeTorRuntime() {}

    /** Install public verified resource references before constructing the core graph. */
    public static synchronized void configure(File root, String selected,
            List<String> bridges, Map<String, List<String>> suppliedDefaults) {
        if (resourceRoot != null) throw new IllegalStateException("Already configured");
        resourceRoot = root;
        mode = checkedMode(selected);
        custom = checkedLines(bridges, 8);
        Map<String, List<String>> copied = new HashMap<>();
        for (String name : new String[]{"obfs4", "snowflake", "webtunnel"}) {
            copied.put(name, checkedLines(suppliedDefaults.getOrDefault(name,
                    Collections.emptyList()), 64));
        }
        defaults = Collections.unmodifiableMap(copied);
        networkAllowed = false;
    }

    /** Register the sole account-owned wrapper without exposing its control credentials. */
    static synchronized void register(BridgeWindowsTorWrapper value) {
        if (wrapper != null) throw new IllegalStateException("Duplicate Tor owner");
        wrapper = value;
    }

    /** Return the authenticated public bundle selected by the parent process. */
    static File resources() {
        File root = resourceRoot;
        if (root == null) throw new IllegalStateException("Missing Tor resource scope");
        return root;
    }

    /** Report whether the latest accepted user action permits internet traffic. */
    static boolean networkAllowed() {
        return networkAllowed;
    }

    /** Return native process/network state rather than a UI-derived ready flag. */
    public static String state() {
        BridgeWindowsTorWrapper value = wrapper;
        return value == null ? "NOT_STARTED" : value.getTorState().name();
    }

    /** Return the currently selected bootstrap transport. */
    public static String mode() {
        return mode;
    }

    /** Revoke internet access without granting bootstrap permission when re-enabled. */
    public static synchronized void setInternetAllowed(boolean allowed) throws IOException {
        if (!allowed) {
            networkAllowed = false;
            internetAllowed = false;
            BridgeWindowsTorWrapper value = wrapper;
            if (value != null && value.isTorRunning()) value.pauseNetwork();
        } else internetAllowed = true;
    }

    /** Apply an ordered action; obsolete HTTP requests cannot undo a later Stop. */
    public static synchronized boolean route(long generation, String selected,
            List<String> bridges, boolean enabled) throws IOException {
        if (generation < epoch || (enabled && !internetAllowed)) return false;
        String checked = checkedMode(selected);
        List<String> cleaned = checkedLines(bridges, 8);
        epoch = generation;
        networkAllowed = false;
        BridgeWindowsTorWrapper value = wrapper;
        if (value != null && value.isTorRunning()) value.pauseNetwork();
        mode = checked;
        custom = cleaned;
        networkAllowed = enabled;
        if (enabled && value != null && value.isTorRunning()) value.enableNetwork(true);
        return true;
    }

    /** Select custom lines for this transport or the reviewed upstream defaults. */
    static List<String> bridgeLines() {
        String selected = mode;
        List<String> values = new ArrayList<>();
        for (String line : custom) {
            if (line.startsWith(selected + " ")) values.add("Bridge " + line);
        }
        if (values.isEmpty()) {
            for (String line : defaults.getOrDefault(selected, Collections.emptyList())) {
                values.add("Bridge " + line);
            }
        }
        return values;
    }

    /** Accept only supported transport names, never arbitrary control directives. */
    private static String checkedMode(String value) {
        if (!("direct".equals(value) || "obfs4".equals(value)
                || "snowflake".equals(value) || "webtunnel".equals(value))) {
            throw new IllegalArgumentException("Unsupported Tor transport");
        }
        return value;
    }

    /** Bound line count/length and prohibit config or control-protocol injection. */
    private static List<String> checkedLines(List<String> values, int maximum) {
        if (values == null || values.size() > maximum) {
            throw new IllegalArgumentException("Invalid Tor bridge list");
        }
        List<String> copied = new ArrayList<>();
        for (String value : values) {
            if (value == null || value.length() > 2048 || value.isEmpty()) {
                throw new IllegalArgumentException("Invalid Tor bridge line");
            }
            for (int index = 0; index < value.length(); index++) {
                if (value.charAt(index) < 32 || value.charAt(index) == 127) {
                    throw new IllegalArgumentException("Invalid Tor bridge line");
                }
            }
            String line = value.startsWith("Bridge ") ? value.substring(7) : value;
            if (!(line.startsWith("obfs4 ") || line.startsWith("snowflake ")
                    || line.startsWith("webtunnel "))) {
                throw new IllegalArgumentException("Unsupported bridge transport");
            }
            copied.add(line);
        }
        return Collections.unmodifiableList(copied);
    }
}
