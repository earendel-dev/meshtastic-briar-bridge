/* SPDX-License-Identifier: GPL-3.0-or-later */
package org.briarproject.briar.headless

import com.fasterxml.jackson.databind.ObjectMapper
import io.javalin.http.BadRequestResponse
import io.javalin.http.Context
import io.javalin.http.ConflictResponse
import org.briarproject.bramble.api.db.ContactExistsException
import org.briarproject.bramble.api.connection.ConnectionManager
import org.briarproject.bramble.api.contact.ContactExchangeManager
import org.briarproject.bramble.api.keyagreement.KeyAgreementResult
import org.briarproject.bramble.api.keyagreement.PayloadParser
import org.briarproject.bramble.api.plugin.duplex.DuplexTransportConnection
import org.briarproject.bramble.keyagreement.BridgeKeyAgreementTask
import java.util.Base64
import java.util.UUID
import javax.inject.Inject
import javax.inject.Provider
import javax.inject.Singleton

/** Own one mutually scanned nearby setup independently of forwarding and remote Tor links. */
@Singleton
internal class BridgeNearby @Inject constructor(
    private val tasks: Provider<BridgeKeyAgreementTask>,
    private val parser: PayloadParser,
    private val exchange: ContactExchangeManager,
    private val connections: ConnectionManager,
    private val mapper: ObjectMapper,
) {
    private class Session(val task: BridgeKeyAgreementTask) {
        val id = UUID.randomUUID().toString()
        var state = "listening"
        var payload = ""
        var cancelled = false
        var scanned = false
        var error = ""
        var contactAuthor = ""
    }
    private var current: Session? = null

    /** Return only the current session's public QR payload and fixed progress state. */
    @Synchronized fun status(ctx: Context): Context = ctx.json(snapshot())

    /** Build an immutable response without exposing keys or contact names. */
    @Synchronized private fun snapshot(): Map<String, String> {
        val session = current ?: return mapOf("state" to "stopped", "session" to "", "payload" to "")
        return mapOf("state" to session.state, "session" to session.id, "payload" to session.payload,
            "error" to session.error, "contactAuthor" to session.contactAuthor)
    }

    /** Replace the previous session only after revoking its callback and socket ownership. */
    fun start(ctx: Context): Context {
        stop()
        val session = Session(tasks.get())
        synchronized(this) { current = session }
        try {
            session.task.listen(object : BridgeKeyAgreementTask.Observer {
                /** Associate payload updates only with the task that generated them. */
                override fun listening(payload: ByteArray) {
                    synchronized(this@BridgeNearby) {
                        if (current === session && !session.cancelled) session.payload = Base64.getEncoder().encodeToString(payload)
                    }
                }
                /** Ignore late results from cancelled/replaced setup attempts. */
                override fun state(state: String) {
                    synchronized(this@BridgeNearby) {
                        if (current === session && !session.cancelled) session.state = state
                    }
                }
                /** Use official authenticated contact exchange, then hand the stream back to Core. */
                override fun finished(result: KeyAgreementResult) {
                    try {
                        synchronized(this@BridgeNearby) { if (session.cancelled || current !== session) return }
                        val contact = exchange.exchangeContacts(result.connection, result.masterKey, result.wasAlice(), true)
                        synchronized(this@BridgeNearby) {
                            if (!session.cancelled && current === session && session.task.release(result.connection)) {
                                connections.manageOutgoingConnection(contact.id, result.transportId, result.connection)
                                session.state = "connected"
                                session.payload = ""
                            }
                        }
                    } catch (error: ContactExistsException) {
                        synchronized(this@BridgeNearby) {
                            if (current === session && !session.cancelled) {
                                session.state = "contact_exists"
                                session.error = "CONTACT_EXISTS"
                                session.contactAuthor = Base64.getEncoder().encodeToString(error.remoteAuthor.id.bytes)
                                session.payload = ""
                            }
                        }
                        try { result.connection.reader.dispose(true, false) } catch (_close: Exception) { }
                        try { result.connection.writer.dispose(true) } catch (_close: Exception) { }
                    } catch (_error: Exception) {
                        synchronized(this@BridgeNearby) { if (current === session) session.error = "CONTACT_EXCHANGE_FAILED" }
                        try { result.connection.reader.dispose(true, false) } catch (_close: Exception) { }
                        try { result.connection.writer.dispose(true) } catch (_close: Exception) { }
                        state("failed")
                    }
                }
            })
        } catch (_error: Exception) {
            session.task.cancel()
            synchronized(this) { if (current === session) session.state = "failed" }
        }
        return status(ctx)
    }

    /** Parse the exact QR bytes with Core's ISO-8859-1 parser; never accept a remote link here. */
    fun scan(ctx: Context): Context {
        val body = mapper.readTree(ctx.body())
        val id = body.path("session").asText()
        val encoded = body.path("payload").asText()
        if (encoded.length !in 4..8192) throw BadRequestResponse()
        val payload = try {
            parser.parse(String(Base64.getDecoder().decode(encoded), Charsets.ISO_8859_1))
        } catch (_error: Exception) { throw BadRequestResponse("Invalid nearby Briar QR") }
        synchronized(this) {
            val session = current ?: throw ConflictResponse()
            if (session.id != id || session.cancelled || session.scanned) throw ConflictResponse()
            session.scanned = true
            session.state = "connecting"
            session.task.connect(payload)
        }
        return status(ctx)
    }

    /** Reject stale dialog closure so it cannot cancel a newer contact setup. */
    fun stopRequest(ctx: Context): Context {
        val id = mapper.readTree(ctx.body()).path("session").asText()
        val session = synchronized(this) {
            val value = current ?: throw ConflictResponse()
            if (value.id != id) throw ConflictResponse()
            value.cancelled = true
            current = null
            value
        }
        session.task.cancel()
        return status(ctx)
    }

    /** Revoke callbacks before asking the task to close its owned network resources. */
    fun stop() {
        val session = synchronized(this) {
            val value = current
            value?.cancelled = true
            current = null
            value
        }
        session?.task?.cancel()
    }
}
