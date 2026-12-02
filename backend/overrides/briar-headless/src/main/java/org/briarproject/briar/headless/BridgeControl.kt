/* SPDX-License-Identifier: GPL-3.0-or-later */
package org.briarproject.briar.headless

import com.fasterxml.jackson.databind.ObjectMapper
import io.javalin.http.BadRequestResponse
import io.javalin.http.Context
import io.javalin.http.NotFoundResponse
import org.bouncycastle.util.encoders.Base64
import org.briarproject.bramble.api.contact.ContactId
import org.briarproject.bramble.api.client.ClientHelper
import org.briarproject.bramble.api.client.ContactGroupFactory
import org.briarproject.bramble.api.versioning.ClientVersioningManager
import org.briarproject.bramble.api.contact.ContactManager
import org.briarproject.bramble.api.connection.ConnectionRegistry
import org.briarproject.bramble.api.db.DatabaseComponent
import org.briarproject.bramble.api.identity.IdentityManager
import org.briarproject.bramble.api.plugin.LanTcpConstants
import org.briarproject.bramble.api.plugin.BluetoothConstants
import org.briarproject.bramble.api.plugin.TransportId
import org.briarproject.bramble.api.plugin.Plugin.PREF_PLUGIN_ENABLE
import org.briarproject.bramble.api.plugin.PluginManager
import org.briarproject.bramble.api.plugin.TorConstants
import org.briarproject.bramble.api.settings.Settings
import org.briarproject.bramble.api.settings.SettingsManager
import org.briarproject.bramble.api.sync.GroupId
import org.briarproject.bramble.api.sync.MessageId
import org.briarproject.bramble.api.system.Clock
import org.briarproject.briar.api.forum.Forum
import org.briarproject.briar.api.blog.BlogManager
import org.briarproject.briar.api.forum.ForumConstants.MAX_FORUM_POST_TEXT_LENGTH
import org.briarproject.briar.api.forum.ForumManager
import org.briarproject.briar.api.forum.ForumSharingManager
import org.briarproject.briar.api.messaging.MessagingConstants.MAX_PRIVATE_MESSAGE_TEXT_LENGTH
import org.briarproject.briar.api.messaging.MessagingManager
import org.briarproject.briar.api.messaging.PrivateMessageFactory
import org.briarproject.briar.api.messaging.PrivateMessageHeader
import org.briarproject.onionwrapper.BridgeTorRuntime
import java.security.MessageDigest
import javax.inject.Inject
import javax.inject.Singleton

/** Authenticated local integration endpoints; protocol cryptography stays in Briar. */
@Singleton
internal class BridgeControl @Inject constructor(
    private val launch: BridgeLaunchConfig,
    private val identities: IdentityManager,
    private val plugins: PluginManager,
    private val connections: ConnectionRegistry,
    private val settings: SettingsManager,
    private val contacts: ContactManager,
    private val database: DatabaseComponent,
    private val messaging: MessagingManager,
    private val messageFactory: PrivateMessageFactory,
    private val clock: Clock,
    private val forums: ForumManager,
    private val blogs: BlogManager,
    private val forumSharing: ForumSharingManager,
    private val mapper: ObjectMapper,
    private val channelEvents: BridgeChannelEvents,
    private val helper: ClientHelper,
    private val contactGroups: ContactGroupFactory,
    private val versioning: ClientVersioningManager,
) {
    private var internetAllowed = launch.internetEnabled
    private var bluetoothAllowed = launch.bluetoothEnabled

    /** Report observed transport state and authenticated contacts, never inferred radio range. */
    private fun channel(id: TransportId, allowed: Boolean): Map<String, Any> {
        val plugin = plugins.getPlugin(id)
        return mapOf("allowed" to allowed, "available" to (plugin != null),
            "state" to (plugin?.state?.name ?: "UNAVAILABLE"),
            "hardware" to ((plugin as? org.briarproject.bramble.plugin.bluetooth.WindowsBluetoothPlugin)
                ?.hardwareStatus ?: "NOT_APPLICABLE"),
            "lastFailure" to ((plugin as? org.briarproject.bramble.plugin.bluetooth.WindowsBluetoothPlugin)
                ?.lastFailure ?: ""),
            "connectedContacts" to connections.getConnectedContacts(id).size)
    }

    /** Inspect authenticated protocol negotiation without returning control payloads or key material. */
    fun synchronization(ctx: Context): Context {
        val txn = database.startTransaction(true)
        try {
            val rows = database.getContacts(txn).take(256).map { contact ->
                val group = contactGroups.createContactGroup(ClientVersioningManager.CLIENT_ID,
                    ClientVersioningManager.MAJOR_VERSION, contact)
                val metadata = helper.getMessageMetadataAsDictionary(txn, group.id)
                mapOf("contactId" to contact.id.int,
                    "privateVisibility" to versioning.getClientVisibility(txn, contact.id,
                        MessagingManager.CLIENT_ID, MessagingManager.MAJOR_VERSION).name,
                    "localUpdates" to metadata.filter { it.value.getBoolean("local") }.keys.map { encoded(it.bytes) },
                    "remoteUpdates" to metadata.filter { !it.value.getBoolean("local") }.keys.map { encoded(it.bytes) })
            }
            database.commitTransaction(txn)
            return ctx.json(rows)
        } finally { database.endTransaction(txn) }
    }

    /** Return actual plugin state and public local identity to the authorized UI. */
    @Synchronized fun status(ctx: Context): Context {
        val author = identities.localAuthor
        return ctx.json(mapOf(
            "protocol" to 1, "nonce" to launch.instanceNonce,
            "nickname" to author.name, "authorId" to encoded(author.id.bytes),
            "publicKey" to encoded(author.publicKey.encoded),
            "tor" to BridgeTorRuntime.state(), "transport" to BridgeTorRuntime.mode(),
            "lan" to (plugins.getPlugin(LanTcpConstants.ID)?.state?.name ?: "UNAVAILABLE"),
            "channels" to mapOf(
                "lan" to channel(LanTcpConstants.ID, settings.getSettings(LanTcpConstants.ID.string)
                    .getBoolean(PREF_PLUGIN_ENABLE, launch.lanEnabled)),
                "bluetooth" to channel(BluetoothConstants.ID, bluetoothAllowed),
                "internet" to channel(TorConstants.ID, internetAllowed)),
            "privateTextLimit" to MAX_PRIVATE_MESSAGE_TEXT_LENGTH,
            "forumTextLimit" to MAX_FORUM_POST_TEXT_LENGTH,
            "capabilities" to listOf("private", "blogs", "forums", "lan", "bluetooth", "managedTor"),
        ))
    }

    /** Apply an ordered Tor permission/route action without replacing contact identities. */
    @Synchronized fun tor(ctx: Context): Context {
        val json = mapper.readTree(ctx.body())
        val epoch = json.path("epoch").asLong(-1)
        val mode = json.path("transport").asText()
        if (epoch < 0 || !json.path("enabled").isBoolean) throw BadRequestResponse()
        val supplied = json.path("bridges")
        if (!supplied.isArray || supplied.size() > 8 || supplied.any { !it.isTextual }) throw BadRequestResponse()
        val enabled = json.path("enabled").asBoolean()
        if (enabled && !internetAllowed) throw BadRequestResponse("Internet disabled in settings")
        val accepted = BridgeTorRuntime.route(epoch, mode, supplied.map { it.asText() }, enabled)
        if (!accepted) return ctx.status(409).json(mapOf("error" to "obsolete_action"))
        val changes = Settings()
        changes[PREF_PLUGIN_ENABLE] = enabled.toString()
        changes[TorConstants.PREF_TOR_NETWORK] = TorConstants.PREF_TOR_NETWORK_WITHOUT_BRIDGES.toString()
        settings.mergeSettings(changes, TorConstants.ID.string)
        return status(ctx)
    }

    /** Apply allowed channels independently from explicit Tor bootstrap permission. */
    @Synchronized fun transports(ctx: Context): Context {
        val json = mapper.readTree(ctx.body())
        for (name in listOf("lan", "bluetooth", "internet")) {
            if (!json.path(name).isBoolean) throw BadRequestResponse()
        }
        // Revocation is fail-closed even if a later settings write fails.
        if (!json.path("internet").asBoolean()) {
            internetAllowed = false
            BridgeTorRuntime.setInternetAllowed(false)
            val stop = Settings()
            stop[PREF_PLUGIN_ENABLE] = "false"
            settings.mergeSettings(stop, TorConstants.ID.string)
        }
        val changes = Settings()
        changes[PREF_PLUGIN_ENABLE] = json.path("lan").asBoolean().toString()
        settings.mergeSettings(changes, LanTcpConstants.ID.string)
        val bt = Settings()
        bt[PREF_PLUGIN_ENABLE] = json.path("bluetooth").asBoolean().toString()
        settings.mergeSettings(bt, BluetoothConstants.ID.string)
        bluetoothAllowed = json.path("bluetooth").asBoolean()
        internetAllowed = json.path("internet").asBoolean()
        BridgeTorRuntime.setInternetAllowed(internetAllowed)
        return status(ctx)
    }

    /** Enable or disable the official LAN transport through its stored native policy. */
    fun lan(ctx: Context): Context {
        val json = mapper.readTree(ctx.body())
        if (!json.path("enabled").isBoolean) throw BadRequestResponse()
        val changes = Settings()
        changes[PREF_PLUGIN_ENABLE] = json.path("enabled").asBoolean().toString()
        settings.mergeSettings(changes, LanTcpConstants.ID.string)
        return status(ctx)
    }

    /** Atomically bind a send to its author and durable idempotency slot in the encrypted DB. */
    fun sendPrivate(ctx: Context): Context {
        val json = mapper.readTree(ctx.body())
        val contactId = ContactId(json.path("contactId").asInt(-1).also { if (it < 1) throw BadRequestResponse() })
        val expected = json.path("authorId").asText()
        val operation = json.path("operationId").asText()
        val text = json.path("text").asText()
        if (!operation.matches(Regex("[a-f0-9]{32,64}")) || expected.length > 128
            || text.isEmpty() || text.toByteArray(Charsets.UTF_8).size > MAX_PRIVATE_MESSAGE_TEXT_LENGTH) throw BadRequestResponse()
        val txn = database.startTransaction(false)
        try {
            val contact = database.getContact(txn, contactId)
            val author = encoded(contact.author.id.bytes)
            if (author != expected) throw NotFoundResponse()
            val namespace = "meshbriar.delivery.v1"
            val retained = settings.getSettings(txn, namespace)
            val prefix = operation + "|" + author + "|"
            val existing = retained.values.firstOrNull { it.startsWith(prefix) }
            val contentHash = encoded(MessageDigest.getInstance("SHA-256").digest(text.toByteArray(Charsets.UTF_8)))
            val id: String
            if (existing != null) {
                val receipt = existing.removePrefix(prefix).split('|', limit = 2)
                if (receipt.size != 2 || receipt[0] != contentHash) return ctx.status(409).json(mapOf("error" to "idempotency_conflict"))
                id = receipt[1]
            }
            else {
                val group = messaging.getConversationId(txn, contactId)
                val message = messageFactory.createLegacyPrivateMessage(group, clock.currentTimeMillis(), text)
                messaging.addLocalMessage(txn, message)
                id = encoded(message.message.id.bytes)
                val slot = (retained["next"]?.toIntOrNull() ?: 0).coerceIn(0, 511)
                val changes = Settings()
                changes["slot_$slot"] = prefix + contentHash + "|" + id
                changes["next"] = ((slot + 1) % 512).toString()
                settings.mergeSettings(txn, changes, namespace)
            }
            database.commitTransaction(txn)
            return ctx.json(mapOf("id" to id, "contactId" to contactId.int, "local" to true,
                                 "duplicate" to (existing != null)))
        } finally {
            database.endTransaction(txn)
        }
    }

    /** Read text only after validating author and conversation membership in one snapshot. */
    fun readPrivate(ctx: Context): Context {
        val contactId = ContactId(ctx.queryParam("contactId")?.toIntOrNull()
            ?.takeIf { it > 0 } ?: throw BadRequestResponse())
        val expected = ctx.queryParam("authorId") ?: throw BadRequestResponse()
        if (expected.length > 128) throw BadRequestResponse()
        val requestedId = ctx.queryParam("messageId")
        val txn = database.startTransaction(true)
        try {
            val contact = database.getContact(txn, contactId)
            if (encoded(contact.author.id.bytes) != expected) throw NotFoundResponse()
            val headers = messaging.getMessageHeaders(txn, contactId)
                .filterIsInstance<PrivateMessageHeader>().sortedBy { it.timestamp }
            val chosen = if (requestedId == null) headers.takeLast(1000)
                else headers.filter { encoded(it.id.bytes) == requestedId }
            var bytes = 0
            val rows = chosen.asReversed().asSequence().map { header ->
                mapOf("id" to encoded(header.id.bytes), "contactId" to contactId.int,
                    "authorId" to expected, "type" to "PrivateMessage", "local" to header.isLocal,
                    "timestamp" to header.timestamp, "read" to header.isRead,
                    "sent" to header.isSent, "seen" to header.isSeen,
                    "text" to messaging.getMessageText(txn, header.id))
            }.takeWhile { row -> bytes += mapper.writeValueAsBytes(row).size; bytes <= 4_000_000 }
                .toList().asReversed()
            database.commitTransaction(txn)
            return ctx.json(rows)
        } finally {
            database.endTransaction(txn)
        }
    }

    /** Read a bounded window of official forum posts, independently of the radio route. */
    fun forumPosts(ctx: Context): Context {
        val group = groupId(ctx.queryParam("group") ?: throw BadRequestResponse())
        forums.getForum(group)
        var bytes = 0
        val local = identities.localAuthor.id
        val requested = ctx.queryParam("messageId")
        val headers = forums.getPostHeaders(group).sortedBy { it.timestamp }
        val selected = if (requested == null) headers.takeLast(1000) else headers.filter { encoded(it.id.bytes) == requested }
        val rows = selected.asReversed().asSequence().map { header ->
            mapOf("id" to encoded(header.id.bytes), "parentId" to header.parentId?.let { encoded(it.bytes) },
                  "timestamp" to header.timestamp, "author" to header.author.name,
                  "authorId" to encoded(header.author.id.bytes), "text" to forums.getPostText(header.id),
                  "local" to (header.author.id == local), "read" to header.isRead)
        }.takeWhile { row -> bytes += mapper.writeValueAsBytes(row).size; bytes <= 4_000_000 }.toList().asReversed()
        return ctx.json(rows)
    }

    /** Sign and store an administrator forum post independently of route selection. */
    fun writeForum(ctx: Context): Context {
        val json = mapper.readTree(ctx.body())
        val group = groupId(json.path("groupId").asText())
        forums.getForum(group)
        val text = json.path("text").asText()
        if (text.isEmpty() || text.toByteArray(Charsets.UTF_8).size > MAX_FORUM_POST_TEXT_LENGTH) throw BadRequestResponse()
        val parent = json.path("parentId").takeUnless { it.isMissingNode || it.isNull || it.asText().isEmpty() }
            ?.let { MessageId(idBytes(it.asText(), MessageId.LENGTH)) }
        val post = forums.createLocalPost(group, text, clock.currentTimeMillis(), parent, identities.localAuthor)
        val header = forums.addLocalPost(post)
        return ctx.json(mapOf("id" to encoded(header.id.bytes), "timestamp" to header.timestamp))
    }

    /** Commit a radio-origin forum post and its durable retry receipt in the same transaction. */
    fun sendForum(ctx: Context): Context {
        val json = mapper.readTree(ctx.body())
        val groupText = json.path("groupId").asText()
        val group = groupId(groupText)
        val operation = json.path("operationId").asText()
        val text = json.path("text").asText()
        if (!operation.matches(Regex("[a-f0-9]{32,64}")) || text.isEmpty()
            || text.toByteArray(Charsets.UTF_8).size > MAX_FORUM_POST_TEXT_LENGTH) throw BadRequestResponse()
        val post = forums.createLocalPost(group, text, clock.currentTimeMillis(), null, identities.localAuthor)
        val txn = database.startTransaction(false)
        try {
            forums.getForum(txn, group)
            val namespace = "meshbriar.forum.delivery.v1"
            val retained = settings.getSettings(txn, namespace)
            val prefix = operation + "|" + groupText + "|"
            val hash = encoded(MessageDigest.getInstance("SHA-256").digest(text.toByteArray(Charsets.UTF_8)))
            val existing = retained.values.firstOrNull { it.startsWith(prefix) }
            val id: String
            if (existing != null) {
                val receipt = existing.removePrefix(prefix).split('|', limit = 2)
                if (receipt.size != 2 || receipt[0] != hash) return ctx.status(409).json(mapOf("error" to "idempotency_conflict"))
                id = receipt[1]
            } else {
                id = encoded(forums.addLocalPost(txn, post).id.bytes)
                val slot = (retained["next"]?.toIntOrNull() ?: 0).coerceIn(0, 511)
                val changes = Settings()
                changes["slot_$slot"] = prefix + hash + "|" + id
                changes["next"] = ((slot + 1) % 512).toString()
                settings.mergeSettings(txn, changes, namespace)
            }
            database.commitTransaction(txn)
            return ctx.json(mapOf("id" to id, "duplicate" to (existing != null)))
        } finally { database.endTransaction(txn) }
    }

    /** List native blog identities separately from display nicknames and the combined admin feed. */
    fun blogSources(ctx: Context): Context = ctx.json(blogs.blogs.filter { !it.isRssFeed }.map { blog ->
        mapOf("id" to encoded(blog.id.bytes), "name" to blog.name,
            "authorId" to encoded(blog.author.id.bytes), "local" to (blog.author.id == identities.localAuthor.id))
    })

    /** Read only the selected signed blog after checking both group and author identities. */
    fun blogPosts(ctx: Context): Context {
        val group = groupId(ctx.queryParam("group") ?: throw BadRequestResponse())
        val expected = ctx.queryParam("authorId") ?: throw BadRequestResponse()
        val blog = blogs.getBlog(group)
        if (expected != encoded(blog.author.id.bytes) || blog.isRssFeed) throw NotFoundResponse()
        var bytes = 0
        val requested = ctx.queryParam("messageId")
        val headers = blogs.getPostHeaders(group).sortedBy { it.timeReceived }
        val selected = if (requested == null) headers.takeLast(1000) else headers.filter { encoded(it.id.bytes) == requested }
        val rows = selected.asReversed().asSequence().map { header ->
            mapOf("id" to encoded(header.id.bytes), "groupId" to encoded(group.bytes),
                "authorId" to encoded(header.author.id.bytes), "text" to blogs.getPostText(header.id),
                "timestamp" to header.timestamp)
        }.takeWhile { row -> bytes += mapper.writeValueAsBytes(row).size; bytes <= 4_000_000 }.toList().asReversed()
        return ctx.json(rows)
    }

    /** List native forum invitations without automatically joining or forwarding them. */
    fun forumInvitations(ctx: Context): Context = ctx.json(forumSharing.invitations.map { item ->
        mapOf("id" to encoded(item.id.bytes), "name" to item.name, "subscribed" to item.isSubscribed,
              "contacts" to item.newSharers.map { mapOf("contactId" to it.id.int, "name" to it.author.name) })
    })

    /** Invite exactly one established contact to an existing native forum. */
    fun inviteForum(ctx: Context): Context {
        val json = mapper.readTree(ctx.body())
        val group = groupId(json.path("groupId").asText())
        forums.getForum(group)
        val contact = ContactId(json.path("contactId").asInt(-1).also { if (it < 1) throw BadRequestResponse() })
        contacts.getContact(contact)
        forumSharing.sendInvitation(group, contact, null)
        return ctx.json(mapOf("accepted" to true))
    }

    /** Accept or decline one native invitation from its actual inviting contact. */
    fun respondForum(ctx: Context): Context {
        val json = mapper.readTree(ctx.body())
        val group = groupId(json.path("groupId").asText())
        val contact = contacts.getContact(ContactId(json.path("contactId").asInt(-1)))
        if (!json.path("accept").isBoolean) throw BadRequestResponse()
        val invitation = forumSharing.invitations.firstOrNull { it.id == group } ?: throw NotFoundResponse()
        if (invitation.newSharers.none { it.id == contact.id }) throw NotFoundResponse()
        val forum = invitation.shareable as? Forum ?: throw NotFoundResponse()
        forumSharing.respondToInvitation(forum, contact, json.path("accept").asBoolean())
        return ctx.json(mapOf("accepted" to true))
    }

    /** Leave the selected forum through its native subscription lifecycle. */
    fun leaveForum(ctx: Context): Context {
        val json = mapper.readTree(ctx.body())
        forums.removeForum(forums.getForum(groupId(json.path("groupId").asText())))
        return ctx.json(mapOf("removed" to true))
    }

    /** Decode a fixed-length group identifier before accessing native state. */
    private fun groupId(value: String) = GroupId(idBytes(value, GroupId.LENGTH))

    /** Reject oversized, malformed or wrong-length protocol identifiers. */
    private fun idBytes(value: String, length: Int): ByteArray {
        if (value.length > 128) throw BadRequestResponse()
        val bytes = try { Base64.decode(value) } catch (_error: Exception) { throw BadRequestResponse() }
        if (bytes.size != length) throw BadRequestResponse()
        return bytes
    }

    /** Encode public native identifiers consistently with the upstream REST API. */
    private fun encoded(bytes: ByteArray) = Base64.toBase64String(bytes)
}
