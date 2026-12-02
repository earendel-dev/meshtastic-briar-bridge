/* SPDX-License-Identifier: GPL-3.0-or-later */
package org.briarproject.briar.headless

import java.util.ArrayDeque
import java.util.logging.Handler
import java.util.logging.Level
import java.util.logging.LogRecord
import java.util.logging.Logger

/** Retain only enumerated native lifecycle warnings; raw messages and exception text are excluded. */
internal object BridgeDiagnostics {
    private var sequence = 0L
    private val events = ArrayDeque<Map<String, Any>>()
    private val loggers = mutableListOf<Logger>()
    private val codes = mapOf(
        "Could not allocate stream context" to "stream_context_unavailable",
        "Cannot use handshake mode stream context" to "unexpected_handshake_context",
        "Unrecognised tag for returning stream" to "return_tag_unrecognised",
        "Expected contact tag, got rendezvous tag" to "unexpected_rendezvous_tag",
        "Wrong contact ID for returning stream" to "return_contact_mismatch",
        "Received handshake tag, expected rotation mode" to "unexpected_handshake_tag",
        "Server socket closed" to "listener_closed",
        "Key agreement failed. Transport was null." to "nearby_no_transport",
        "Starting BQP protocol" to "nearby_protocol_started",
        "Finished BQP protocol" to "nearby_protocol_finished",
        "Sent ack" to "sync_ack_sent", "Sent batch" to "sync_batch_sent",
        "Sent offer" to "sync_offer_sent", "Sent request" to "sync_request_sent",
        "Generated ack: true" to "sync_ack_ready", "Generated batch: true" to "sync_batch_ready",
        "Generated offer: true" to "sync_offer_ready", "Generated request: true" to "sync_request_ready",
        "Generated offer: false" to "sync_no_offer", "Sending keepalive" to "sync_keepalive",
        "End of stream" to "sync_stream_ended")

    /** Install local in-memory handlers without re-enabling raw console or disk logging. */
    fun install() {
        for (name in listOf("org.briarproject.bramble.connection", "org.briarproject.bramble.plugin",
                            "org.briarproject.bramble.keyagreement", "org.briarproject.bramble.sync",
                            "org.briarproject.bramble.versioning", "org.briarproject.bramble.client",
                            "org.briarproject.briar.messaging", "org.briarproject.briar.sharing",
                            "org.briarproject.briar.blog", "org.briarproject.briar.forum")) {
            val logger = Logger.getLogger(name)
            loggers.add(logger)
            logger.useParentHandlers = false
            logger.level = Level.ALL
            logger.addHandler(object : Handler() {
                /** Accept fixed source messages or a Java exception class, never exception contents. */
                override fun publish(record: LogRecord) {
                    val known = codes[record.message]
                    val exception = record.thrown?.javaClass?.simpleName?.takeIf { it.matches(Regex("[A-Za-z0-9_]{1,80}")) }
                    if (known != null) retain(known)
                    else if (exception != null) retain("exception_" + exception)
                }
                /** No file or buffered stream exists behind this handler. */
                override fun flush() { }
                /** Native process ownership ends the diagnostic scope. */
                override fun close() { }
            })
        }
    }

    /** Retain a bounded anonymous sequence independent of untrusted remote timestamps. */
    @Synchronized private fun retain(code: String) {
        events.addLast(mapOf("sequence" to ++sequence, "code" to code))
        while (events.size > 512) events.removeFirst()
    }

    /** Return a copy so API serialization cannot race logging threads. */
    @Synchronized fun snapshot(): Map<String, Any> = mapOf("sequence" to sequence, "events" to events.toList())
}
