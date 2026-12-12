/* SPDX-License-Identifier: GPL-3.0-or-later */
package org.briarproject.briar.headless

import org.briarproject.bramble.api.event.Event
import org.briarproject.bramble.api.event.EventBus
import org.briarproject.bramble.api.event.EventListener
import org.briarproject.briar.api.forum.event.ForumPostReceivedEvent
import org.briarproject.briar.api.blog.event.BlogPostAddedEvent
import org.briarproject.briar.headless.event.WebSocketController
import org.briarproject.briar.headless.json.JsonDict
import javax.inject.Inject
import javax.inject.Singleton

/** Announce exact native arrival IDs so routing does not infer freshness from a sender clock. */
@Singleton
internal class BridgeChannelEvents @Inject constructor(events: EventBus,
    private val socket: WebSocketController) : EventListener {
    init { events.addListener(this) }

    /** Keep text and author lookup behind the authenticated, source-bound read endpoints. */
    override fun eventOccurred(event: Event) {
        when (event) {
            is ForumPostReceivedEvent -> socket.sendEvent("BridgeForumMessage",
                JsonDict("groupId" to event.groupId.bytes, "id" to event.header.id.bytes))
            is BlogPostAddedEvent -> socket.sendEvent("BridgeBlogMessage",
                JsonDict("groupId" to event.groupId.bytes, "id" to event.header.id.bytes))
        }
    }
}
