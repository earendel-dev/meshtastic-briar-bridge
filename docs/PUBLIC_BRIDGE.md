# Independent public and private bridges

Alpha 0.000. Public mode is opt-in. The automated tests exercise forwarding without RF.

## Ownership and route boundaries

The existing BridgeEngine and official native Briar Core remains the protocol owner. Private routing retains its exact contact/node/PKI checks. `public_bridge.py` owns only broadcast text for one selected public source and configured channel. No service events, files, private groups, blogs, private Bitchat envelopes or location chats are admitted. Administrator-origin local posts are excluded from automatic RF forwarding.

Public queues bind the native source identifier, local radio number, channel index and a fingerprint of complete channel settings, including the PSK. A key/index/source change freezes old work rather than relabelling it. A missing forum/channel stops only the affected mode. Disconnection defers queued work; reconnection rechecks identity. Configuring another private conversation does not reset the public queue or timer.

`radio_ownership.py` retains in-process leases. `radio_shared.py` adds a versioned Windows named-pipe owner under the current user's private LocalAppData directory. The local pipe is restricted to its owner and SYSTEM. A user-bound DPAPI credential authenticates each connection with a finite deadline before bounded JSON decoding. Only explicit cache reads, heartbeat, guarded channel configuration and SDK submission operations are exposed. No token, PSK, native account credential or message body enters the event log; the separate bounded queue sidecar protects retained text under the existing profile encryption. Incoming SDK callbacks use a separate bounded event queue, not the transport mutation lock.

One physical SDK connection is shared for the same normalized explicit endpoint in both applications. Protected live-owner discovery hints expose an already connected endpoint to the other application without opening another hardware connection. Owner process creation time rejects stale PID reuse. Different endpoint aliases/transports are not automatically proven to be the same physical device: select the same endpoint in both applications. The first process owns the service lifetime; if it exits, peers recover using their existing connection recovery. Switching a mode alone does not close the SDK lease.

## Scheduling, deduplication and text

Each public route has an independent generation, direction, automatic/interval/one-shot policy, interval and batch snapshot. Stop/direction/block changes are rechecked after awaited reads and at final submission. A separate public task prevents radio pacing from blocking private schedules or UI heartbeat events. The shared scheduler bounds outstanding TX jobs at 200, prioritizes private over queued public work and spaces public packets by 15 seconds. In-progress SDK calls cannot be revoked retrospectively.

The public text queue holds up to 200 items across 16 route scopes. The duplicate cache holds 4096 identities based on the network, stable source, author and native message ID. The queue and shared Windows radio owner use an `[MB1:origin:part/count]` marker internally. The SDK receives only the message text and enabled attribution. Text preserves UTF-8 code points and each packet fits within 220 bytes. The shared owner suppresses duplicate handoffs and keeps the origin available to the second local bridge.

Opaque duplicate IDs and bounded public text queues are saved in a protected per-profile sidecar. Unsent work restores only to the exact source/local-radio/channel/fingerprint scope. An uncertain state is committed before either external chat or radio handoff, so a crash cannot automatically replay a possibly completed operation. Uncertain work is never automatically retransmitted or moved to reserve. Memory-only sessions retain RAM-only behavior. See [recovery and its limits](AUTONOMY.md). The Bridge tab opens a public queue review with on-demand message previews. Pending and uncertain items can be discarded. An uncertain item can be requeued only on its original active route after a duplicate warning. Its normal schedule applies. Size rejections and removals due to blocking are shown as content-free records for the current session.

Starting an open or factory-key channel requires explicit confirmation. That permission is bound to the source, local radio and exact channel fingerprint. Automatic recovery may use a previously confirmed matching route. Secondary slots with an inherited key must be explicitly reselected if they were saved by an older build using the old fingerprint. A blocked Meshtastic ID filters incoming channel traffic in this gateway; channel access itself follows the radio's channel key. Legacy queued radio texts without sender IDs are conservatively discarded when a radio block is applied.

Public Bitchat broadcasts, Briar forum posts and Meshtastic broadcasts carry plain message text with the configured attribution. The shared radio owner preserves origin IDs locally. Independent gateways may forward the same text again when they serve overlapping audiences. Use a single bidirectional gateway per public route to avoid feedback loops. Channel broadcasts have no universal receiver ACK or human read receipt.

## Persistence and native APIs

Settings contains independent source-tag (default off) and sender-nickname
(default on) switches, saved automatically for new public messages in either
direction. Turning both off omits the attribution prefix.
The forum's native authenticated author remains the gateway account; the visible
forwarded nickname is part of the message body. Existing posts are not rewritten.

The optional network tag and nickname are added before the split and count
toward the packet size. Meshtastic clients receive each part as a separate
message. Old Meshtastic packets with a marker remain readable in the desktop views.


Legacy profiles keep private mode enabled and public mode disabled. New settings are versioned and stored using the existing protected profile system. Both modes retain separate selections and timing. No device configuration changes during migration or startup. A public channel can be created only with its explicit UI action, in a disabled secondary slot, using a new 32-byte PSK. The creation dialog suggests Mesh plus four fresh random digits, within the 11-byte name limit; the user may edit it. Refresh/Create are content-sized actions below the channel selector. Existing primary channels, PSKs and radio settings remain intact.

Briar uses authenticated native forums, bridge/forum/posts, bridge/forum/send and official Core forum invitation/synchronization. Radio-origin posts use existing transactional operation IDs. No private group or private-message emulation is used.

## Reproducible acceptance

Run the full offline unittest suite. `tests/test_public_bridge.py` covers forbidden private/service/channel ingress, selected source, old-history baseline, duplicate IDs, equal distinct texts, direction changes, cancellation after awaited state, key changes, private priority, one-shot boundaries, reconnect, overflow, uncertain sends and Unicode fragmentation. `tests/test_public_widgets.py` exercises the actual mode controls and public-only readiness.

`tools/check_shared_radio.py --client-root PATH_TO_OTHER_BRIDGE` runs two real Windows processes against an inert SDK. It asserts one SDK owner, duplicate origin suppression, private-first scheduling, cancellation of public work queued before Stop, independent leases and final close. It sends no physical packets. tools/check_native_routes.py --assets-root PATH_TO_PREPARED_RUNTIME creates two isolated real native accounts, pairs them over LAN, shares an actual forum, verifies both private and public route legs, no old-history flood and independent live switches, while radio handoffs use an inert sink.

Physical acceptance still needs real phones and radios for public-only, private-only and simultaneous four-mode exchange; COM/TCP/BLE ownership and reconnect; matching/changed PSKs and removed channels; missing forums; long Cyrillic messages over RF; multiple gateway radios; and actual participant receipt. Preserve these as pending until observed.

Channel management now belongs to each primary/reserve node card. Confirmed Delete disables only the selected secondary slot and verifies readback without shifting other slots. Reserve is manual and off by default; [AUTONOMY.md](AUTONOMY.md) describes exact identity checks and service probes.
