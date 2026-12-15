/* SPDX-License-Identifier: GPL-3.0-or-later */
package org.briarproject.briar.headless

import com.fasterxml.jackson.databind.JsonNode
import java.io.File
import java.io.InputStream
import java.io.ByteArrayOutputStream

/** Validated private launch parameters delivered through the parent's stdin pipe. */
internal data class BridgeLaunchConfig(
    val nickname: String,
    var password: String,
    val authToken: String,
    val instanceNonce: String,
    val socksPort: Int,
    val controlPort: Int,
    val lanEnabled: Boolean,
    val bluetoothEnabled: Boolean,
    val internetEnabled: Boolean,
    val torRoot: File,
    val mode: String,
    val bridges: List<String>,
    val defaults: Map<String, List<String>>,
    var previousPassword: String = "",
) {
    /** Never expose launch credentials through an incidental diagnostic rendering. */
    override fun toString(): String = "BridgeLaunchConfig(<protected>)"

    companion object {
        /** Read one bounded JSON frame without printing or persisting its secrets. */
        fun read(input: InputStream): BridgeLaunchConfig {
            val bytes = ByteArrayOutputStream()
            while (true) {
                val value = input.read()
                require(value >= 0) { "Missing launch frame" }
                if (value == 10) break
                require(bytes.size() < 128 * 1024) { "Launch frame exceeds its bound" }
                bytes.write(value)
            }
            val json = com.fasterxml.jackson.databind.ObjectMapper().readTree(bytes.toByteArray())
            require(json.isObject)
            val nickname = text(json, "nickname", 64)
            val password = text(json, "password", 512)
            val token = text(json, "auth_token", 128)
            val nonce = text(json, "nonce", 64)
            val socks = json.path("socks_port").asInt()
            val control = json.path("control_port").asInt()
            require(password.length >= 8)
            require(token.matches(Regex("[A-Za-z0-9+/=_-]{40,128}")))
            require(nonce.matches(Regex("[a-f0-9]{32,64}")))
            require(socks in 1024..65535 && control in 1024..65535 && socks != control)
            val root = File(text(json, "tor_root", 4096)).canonicalFile
            require(root.isDirectory)
            require(File(root, "tor/tor.exe").isFile)
            val mode = json.path("transport").asText("direct")
            require(mode in setOf("direct", "obfs4", "snowflake", "webtunnel"))
            val bridges = lines(json.path("bridges"), 8)
            val defaults = mutableMapOf<String, List<String>>()
            val suppliedDefaults = json.path("bridge_defaults")
            for (name in listOf("obfs4", "snowflake", "webtunnel")) {
                defaults[name] = lines(suppliedDefaults.path(name), 64)
            }
            val previous = if (json.has("previous_password")) text(json, "previous_password", 512) else ""
            require(previous.isEmpty() || previous.length >= 8)
            return BridgeLaunchConfig(nickname, password, token, nonce, socks, control,
                json.path("lan_enabled").asBoolean(true), json.path("bluetooth_enabled").asBoolean(true),
                json.path("internet_enabled").asBoolean(true), root, mode, bridges, defaults, previous)
        }

        /** Accept a nonempty scalar without control characters or oversized text. */
        private fun text(json: JsonNode, name: String, maximum: Int): String {
            val node = json.path(name)
            require(node.isTextual)
            val value = node.asText()
            require(value.isNotEmpty() && value.length <= maximum && value.none { it.code < 32 })
            return value
        }

        /** Validate public transport lines while preventing torrc/control injection. */
        private fun lines(json: JsonNode, maximum: Int): List<String> {
            if (json.isMissingNode || json.isNull) return emptyList()
            require(json.isArray && json.size() <= maximum)
            return json.map {
                require(it.isTextual)
                val line = it.asText()
                require(line.isNotBlank() && line.toByteArray(Charsets.UTF_8).size <= 2048)
                require(line.none { char -> char.code < 32 || char.code == 127 })
                line.removePrefix("Bridge ").trim()
            }
        }
    }
}
