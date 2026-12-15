/* SPDX-License-Identifier: GPL-3.0-or-later */
package org.briarproject.briar.headless

import org.briarproject.bramble.api.account.AccountManager
import org.briarproject.bramble.api.crypto.DecryptionException
import org.briarproject.bramble.api.lifecycle.LifecycleManager
import org.briarproject.bramble.api.plugin.Plugin.PREF_PLUGIN_ENABLE
import org.briarproject.bramble.api.plugin.TorConstants
import org.briarproject.bramble.api.settings.Settings
import org.briarproject.bramble.api.settings.SettingsManager
import org.briarproject.bramble.api.plugin.LanTcpConstants
import org.briarproject.bramble.api.plugin.BluetoothConstants
import javax.inject.Inject
import javax.inject.Singleton

/** Own the official account/database lifecycle without a separate CLI session. */
interface BriarService {
    /** Authenticate the native account and start its transport/services graph. */
    fun start()
    /** Stop native services and close the encrypted database. */
    fun stop()
}

/** Apply the parent's transport permissions before any native service can start. */
@Singleton
internal class BriarServiceImpl @Inject constructor(
    private val accountManager: AccountManager,
    private val lifecycleManager: LifecycleManager,
    private val settingsManager: SettingsManager,
    private val launch: BridgeLaunchConfig,
    private val contactBook: BridgeContactBook,
) : BriarService {
    /** Create or unlock using the protected account secret supplied by the parent. */
    override fun start() {
        try {
            if (accountManager.accountExists()) {
                var activePassword = launch.password
                try {
                    accountManager.signIn(activePassword)
                } catch (error: DecryptionException) {
                    if (launch.previousPassword.isEmpty()) throw error
                    activePassword = launch.previousPassword
                    accountManager.signIn(activePassword)
                }
                // Rewriting both Core key files also repairs an interrupted migration.
                if (launch.previousPassword.isNotEmpty()) {
                    accountManager.changePassword(activePassword, launch.password)
                    accountManager.signIn(launch.password)
                }
            } else {
                check(accountManager.createAccount(launch.nickname, launch.password))
            }
        } finally {
            launch.password = ""
            launch.previousPassword = ""
        }
        val key = accountManager.databaseKey ?: throw IllegalStateException("Account unavailable")
        lifecycleManager.registerOpenDatabaseHook { transaction ->
            val tor = Settings()
            tor[PREF_PLUGIN_ENABLE] = "false"
            // The reviewed wrapper owns explicit bridge transport selection.
            tor[TorConstants.PREF_TOR_NETWORK] = TorConstants.PREF_TOR_NETWORK_WITHOUT_BRIDGES.toString()
            settingsManager.mergeSettings(transaction, tor, TorConstants.ID.string)
            val lan = Settings()
            lan[PREF_PLUGIN_ENABLE] = launch.lanEnabled.toString()
            settingsManager.mergeSettings(transaction, lan, LanTcpConstants.ID.string)
            val bluetooth = Settings()
            bluetooth[PREF_PLUGIN_ENABLE] = launch.bluetoothEnabled.toString()
            settingsManager.mergeSettings(transaction, bluetooth, BluetoothConstants.ID.string)
        }
        val result = lifecycleManager.startServices(key)
        check(result == LifecycleManager.StartResult.SUCCESS)
        lifecycleManager.waitForStartup()
    }

    /** Drain the official core rather than deleting an open account database. */
    override fun stop() {
        lifecycleManager.stopServices()
        lifecycleManager.waitForShutdown()
    }
}
