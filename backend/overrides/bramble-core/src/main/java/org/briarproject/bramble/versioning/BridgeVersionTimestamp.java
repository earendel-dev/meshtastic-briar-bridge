/* SPDX-License-Identifier: GPL-3.0-or-later */
package org.briarproject.bramble.versioning;

/** Prevent identical client-state messages from colliding when peers have synchronized clocks. */
public final class BridgeVersionTimestamp {
    /** No additional protocol owner or state is needed for this timestamp convention. */
    private BridgeVersionTimestamp() {}

    /** Keep the standard millisecond timestamp within one millisecond while separating peer roles. */
    public static long distinct(long now, int authorOrder) {
        if (now < 0 || authorOrder == 0) throw new IllegalArgumentException("Invalid peer clock scope");
        return (now / 2) * 2 + (authorOrder < 0 ? 0 : 1);
    }
}
