/* SPDX-License-Identifier: GPL-3.0-or-later */
package org.briarproject.briar.headless

import com.fasterxml.jackson.databind.ObjectMapper
import com.fasterxml.jackson.databind.JsonNode
import com.fasterxml.jackson.core.JsonProcessingException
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

    /** Replace the previous session and complete listening before another request can use it. */
    @Synchronized fun start(ctx: Context): Context {
        stop()
        val session = Session(tasks.get())
        current = session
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
        val body = requestBody(ctx)
        val id = body.path("session")
        val encoded = body.path("payload")
        if (!id.isTextual || !encoded.isTextual || encoded.textValue().length !in 4..5464)
            throw BadRequestResponse()
        val payload = try {
            val bytes = Base64.getDecoder().decode(encoded.textValue())
            require(bytes.size in 1..4096)
            parser.parse(String(bytes, Charsets.ISO_8859_1))
        } catch (_error: Exception) { throw BadRequestResponse("Invalid nearby Briar QR") }
        synchronized(this) {
            val session = current ?: throw ConflictResponse()
            if (session.id != id.textValue() || session.cancelled || session.scanned || session.state != "listening")
                throw ConflictResponse()
            session.scanned = true
            session.state = "connecting"
            session.task.connect(payload)
            return status(ctx)
        }
    }

    /** Reject stale dialog closure so it cannot cancel a newer contact setup. */
    @Synchronized fun stopRequest(ctx: Context): Context {
        val id = requestBody(ctx).path("session")
        if (!id.isTextual) throw BadRequestResponse()
        if (current?.id != id.textValue()) throw ConflictResponse()
        stop()
        return status(ctx)
    }

    /** Restrict nearby requests to JSON objects with sanitized parse failures. */
    private fun requestBody(ctx: Context): JsonNode {
        val body = try { mapper.readTree(ctx.body()) }
        catch (_error: JsonProcessingException) { throw BadRequestResponse() }
        if (body == null || !body.isObject) throw BadRequestResponse()
        return body
    }

    /** Revoke callbacks before asking the task to close its owned network resources. */
    @Synchronized fun stop() {
        val session = current
        session?.cancelled = true
        current = null
        session?.task?.cancel()
    }
}
