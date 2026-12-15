/* SPDX-License-Identifier: GPL-3.0-or-later */
import java.io.IOException;
import java.util.List;
import java.util.Map;
import java.util.logging.Level;
import java.util.logging.Logger;
import org.briarproject.briar.headless.BridgeDiagnostics;

/** Check that native diagnostics retain bounded fixed codes without peer or exception contents. */
public final class DiagnosticPrivacySmoke {
    /** Unknown messages are ignored and exception contents never enter the retained snapshot. */
    public static void main(String[] args) {
        BridgeDiagnostics.INSTANCE.install();
        Logger logger = Logger.getLogger("org.briarproject.bramble.sync.PrivacyFixture");
        String secret = "private-peer-name-aa:bb:cc:dd:ee:ff";
        logger.info(secret);
        logger.log(Level.WARNING, secret, new IOException(secret));
        Map<String, Object> before = BridgeDiagnostics.INSTANCE.snapshot();
        if (before.toString().contains(secret) || !before.toString().contains("exception_IOException"))
            throw new AssertionError("Native diagnostics leaked dynamic values");
        for (int index = 0; index < 700; index++) logger.info("Sent ack");
        Map<String, Object> after = BridgeDiagnostics.INSTANCE.snapshot();
        if (((List<?>) after.get("events")).size() != 512 || after.toString().contains(secret))
            throw new AssertionError("Native diagnostic retention is unbounded");
        System.out.println("{\"native_diagnostic_bound\":512,\"dynamic_values_retained\":false}");
    }
}
