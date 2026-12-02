/* SPDX-License-Identifier: GPL-3.0-or-later */
package org.briarproject.briar.headless

import com.fasterxml.jackson.databind.ObjectMapper
import com.fasterxml.jackson.databind.node.ObjectNode
import io.javalin.http.BadRequestResponse
import io.javalin.http.ConflictResponse
import io.javalin.http.Context
import org.bouncycastle.util.encoders.Base64
import org.briarproject.bramble.api.connection.ConnectionRegistry
import org.briarproject.bramble.api.contact.Contact
import org.briarproject.bramble.api.contact.ContactId
import org.briarproject.bramble.api.contact.ContactManager
import org.briarproject.bramble.api.db.DatabaseComponent
import org.briarproject.bramble.api.db.Transaction
import org.briarproject.bramble.api.plugin.BluetoothConstants
import org.briarproject.bramble.api.properties.TransportPropertyManager
import org.briarproject.bramble.api.settings.Settings
import org.briarproject.bramble.api.settings.SettingsManager
import org.briarproject.bramble.api.system.Clock
import javax.inject.Inject
import javax.inject.Singleton

/** Keep local contact dates in Core's encrypted database and delegate deletion to Core. */
@Singleton
internal class BridgeContactBook @Inject constructor(
    private val contacts: ContactManager,
    private val database: DatabaseComponent,
    private val settings: SettingsManager,
    private val properties: TransportPropertyManager,
    private val connections: ConnectionRegistry,
    private val mapper: ObjectMapper,
    private val clock: Clock,
) : ContactManager.ContactHook {
    private val namespace = "org.briarproject.bridge.contactbook"

    init { contacts.registerContactHook(this) }

    /** Read local-only dates within the caller's contact transaction. */
    private fun dates(txn: Transaction): ObjectNode =
        mapper.readTree(settings.getSettings(txn, namespace)["dates"] ?: "{}") as ObjectNode

    /** Replace a single encrypted setting so deletion does not leave identifier tombstones. */
    private fun save(txn: Transaction, values: ObjectNode) {
        val update = Settings()
        update["dates"] = mapper.writeValueAsString(values)
        settings.mergeSettings(txn, update, namespace)
    }

    /** Record the real local add time atomically with every newly created native contact. */
    override fun addingContact(txn: Transaction, contact: Contact) {
        val values = dates(txn)
        values.put(Base64.toBase64String(contact.author.id.bytes), clock.currentTimeMillis())
        save(txn, values)
    }

    /** Remove local metadata in the same transaction as Core's contact/history removal. */
    override fun removingContact(txn: Transaction, contact: Contact) {
        val values = dates(txn)
        values.remove(Base64.toBase64String(contact.author.id.bytes))
        save(txn, values)
        val notes = mapper.readTree(settings.getSettings(txn, namespace)["notes"] ?: "{}") as ObjectNode
        notes.remove(Base64.toBase64String(contact.author.id.bytes))
        val update = Settings()
        update["notes"] = mapper.writeValueAsString(notes)
        settings.mergeSettings(txn, update, namespace)
    }

    /** Save local-only free-form notes with the author check and edit in one native transaction. */
    fun note(ctx: Context): Context {
        val body = mapper.readTree(ctx.body())
        val note = body.path("note")
        if (!note.isTextual || note.asText().toByteArray(Charsets.UTF_8).size > 4096
                || !body.path("contactId").isInt || !body.path("key").isTextual) throw BadRequestResponse()
        val txn = database.startTransaction(false)
        try {
            val contact = contacts.getContact(txn, ContactId(body.path("contactId").asInt()))
            val author = Base64.toBase64String(contact.author.id.bytes)
            if (author != body.path("key").asText()) throw ConflictResponse()
            val notes = mapper.readTree(settings.getSettings(txn, namespace)["notes"] ?: "{}") as ObjectNode
            if (note.asText().isEmpty()) notes.remove(author) else notes.put(author, note.asText())
            val update = Settings()
            update["notes"] = mapper.writeValueAsString(notes)
            settings.mergeSettings(txn, update, namespace)
            database.commitTransaction(txn)
            return ctx.json(mapOf("saved" to true))
        } finally { database.endTransaction(txn) }
    }

    /** Return authenticated contact identities plus only the Bluetooth address Core actually knows. */
    fun list(ctx: Context): Context {
        val addresses = properties.getRemoteProperties(BluetoothConstants.ID)
        val txn = database.startTransaction(true)
        try {
            val values = dates(txn)
            val notes = mapper.readTree(settings.getSettings(txn, namespace)["notes"] ?: "{}")
            val rows = contacts.getContacts(txn).map { contact ->
                val author = Base64.toBase64String(contact.author.id.bytes)
                val address = addresses[contact.id]?.get(BluetoothConstants.PROP_ADDRESS)
                    ?.takeIf { it.matches(Regex("(?i)([0-9a-f]{2}:){5}[0-9a-f]{2}")) }
                    ?.takeUnless { it == "02:00:00:00:00:00" || it == "00:00:00:00:00:00" }
                mapOf("key" to author, "contactId" to contact.id.int,
                    "name" to (contact.alias ?: contact.author.name),
                    "authorName" to contact.author.name, "verified" to contact.isVerified,
                    "connected" to connections.isConnected(contact.id),
                    "added_at" to values[author]?.asLong()?.let { it / 1000.0 },
                    "address" to address, "device" to null, "note" to (notes[author]?.asText() ?: ""))
            }
            database.commitTransaction(txn)
            return ctx.json(rows)
        } finally { database.endTransaction(txn) }
    }

    /** A stale numeric contact ID cannot remove a different author after list refresh/recovery. */
    fun delete(ctx: Context): Context {
        val body = mapper.readTree(ctx.body())
        if (!body.path("contactId").isInt || !body.path("key").isTextual) throw BadRequestResponse()
        val txn = database.startTransaction(false)
        try {
            val contact = contacts.getContact(txn, ContactId(body.path("contactId").asInt()))
            if (Base64.toBase64String(contact.author.id.bytes) != body.path("key").asText())
                throw ConflictResponse()
            contacts.removeContact(txn, contact.id)
            database.commitTransaction(txn)
            return ctx.json(mapOf("deleted" to true))
        } finally { database.endTransaction(txn) }
    }
}
