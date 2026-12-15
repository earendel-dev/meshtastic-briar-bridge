/* SPDX-License-Identifier: GPL-3.0-or-later */
package org.briarproject.briar.headless

import com.fasterxml.jackson.databind.ObjectMapper
import org.briarproject.bramble.BrambleCoreEagerSingletons
import org.briarproject.bramble.BrambleJavaEagerSingletons
import org.briarproject.briar.BriarCoreEagerSingletons
import org.briarproject.onionwrapper.BridgeTorRuntime
import java.io.File
import java.util.logging.Level
import java.util.logging.LogManager
import kotlin.system.exitProcess

/** Start the embedded official core using private IPC rather than console prompts. */
fun main(args: Array<String>) {
    try {
        require(args.size == 2 && args[0] == "--data-dir")
        System.setProperty("org.slf4j.simpleLogger.defaultLogLevel", "off")
        LogManager.getLogManager().getLogger("").level = Level.OFF
        BridgeDiagnostics.install()
        val launch = BridgeLaunchConfig.read(System.`in`)
        val directory = File(args[1]).canonicalFile
        require(directory.isDirectory)
        BridgeTorRuntime.configure(launch.torRoot, launch.mode, launch.bridges, launch.defaults)
        BridgeTorRuntime.setInternetAllowed(launch.internetEnabled)
        val app = DaggerBriarHeadlessApp.builder()
            .headlessModule(HeadlessModule(directory, launch)).build()
        BrambleCoreEagerSingletons.Helper.injectEagerSingletons(app)
        BrambleJavaEagerSingletons.Helper.injectEagerSingletons(app)
        BriarCoreEagerSingletons.Helper.injectEagerSingletons(app)
        HeadlessEagerSingletons.Helper.injectEagerSingletons(app)
        val server = app.getRouter().start(launch.authToken, 0, false)
        val ready = mapOf("protocol" to 1, "port" to server.port(), "nonce" to launch.instanceNonce)
        println("MESHBRIAR_READY " + ObjectMapper().writeValueAsString(ready))
        System.out.flush()
    } catch (_error: Throwable) {
        // Native/Core exceptions can contain paths, peer names or protocol data.
        // The parent receives a fixed reason and owns process-tree cleanup.
        println("MESHBRIAR_ERROR initialization_failed")
        System.out.flush()
        exitProcess(2)
    }
}
