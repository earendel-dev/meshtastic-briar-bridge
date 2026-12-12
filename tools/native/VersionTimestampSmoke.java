/* SPDX-License-Identifier: GPL-3.0-or-later */
import org.briarproject.bramble.versioning.BridgeVersionTimestamp;

/** Check deterministic same-clock separation without changing Briar's message format. */
public final class VersionTimestampSmoke {
    /** Opposite authenticated author orders must produce disjoint timestamps for every clock phase. */
    public static void main(String[] args) {
        for (long now = 1_700_000_000_000L; now < 1_700_000_010_000L; now++) {
            long first = BridgeVersionTimestamp.distinct(now, -1);
            long second = BridgeVersionTimestamp.distinct(now, 1);
            if (first == second || (first & 1) != 0 || (second & 1) != 1
                || Math.abs(first - now) > 1 || Math.abs(second - now) > 1)
                throw new AssertionError("Client-state timestamp roles collided");
        }
        System.out.println("{\"synchronized_clock_cases\":10000,\"peer_role_collision\":false,\"maximum_adjustment_ms\":1}");
    }
}
