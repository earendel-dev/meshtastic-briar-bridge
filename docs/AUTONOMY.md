# Radio profiles, recovery and diagnostics

The Bridge tab keeps Start, Stop and the existing full application Wipe in the header. All tabs use the same compact card/control style. New profiles use the Bitchat theme; an explicitly saved Dark or Light theme is retained.

## Primary and reserve

Each radio card owns its endpoint, private PKI recipient and public channel. Refresh/Create/Delete actions sit below that card's channel choice. The reserve card stays visible and gray while disabled, retaining its draft. Reserve is off by default. Configuring it does not create a second channel or send radio traffic.

To switch, Stop the bridge, enable the reserve card if needed, select its endpoint, Refresh and explicitly Use that configuration, then Start. Switching never readdresses old queued work or moves unconfirmed packets to another node. Administrator Meshtastic Chat retains its own independent connection and conversation. There is no automatic failover or load balancing.

Refresh checks the selected connection and reads cached node/channel configuration. A successful check is dated; it is not a promise that a disconnected probe remains connected. Create suggests an editable Mesh plus four fresh random digits and creates one free secondary slot with a random 32-byte PSK. Its name is limited to 11 UTF-8 bytes. Other participants must separately obtain the compatible channel configuration.

Delete requires confirmation of the displayed radio and secondary channel. It disables that one slot and clears its settings, then requests device readback. It refuses primary channels, a changed local radio or changed channel fingerprint. It does not call the SDK's index-shifting deleteChannel operation. Unrelated slots must remain identical. An unconfirmed result requires Refresh and manual inspection before another attempt; there is no automatic retry.

## Local recovery and resume

Watchdog is enabled by default. It permits existing bounded reconnection of failed local radio/client transports. Turning it off suppresses automatic recovery; explicit connection actions remain available. User chat silence is not a link failure. The local TCP PhoneAPI inactivity deadline applies only to firmware known to reply to local heartbeats (2.7.24+); older or unknown firmware relies on transport/SDK failure signals. These local API heartbeats do not broadcast mesh PINGs.

**Auto-start saved bridge** on the Bridge tab is enabled by default. A new profile has no saved start. After a successful Start, the protected profile retains the selected routes and exact local node, recipient key and channel fingerprint. On the next launch, an enabled checkbox allows the application to verify and start those same routes without clicking **Use for bridge** again. Automatic connection recovery is a separate setting. Stop cancels the saved start, including a start already being verified. A changed identity or key requires Refresh and an explicit new selection. Closing the app while the bridge is running preserves the saved start. A protected profile still requires the user to unlock it.

Public queues are encrypted in the existing protected per-profile sidecar. Bounds are 200 items, 512 KiB of UTF-8 text, 16 route scopes and 4096 duplicate IDs. The source, local radio, channel index and full channel-settings fingerprint bind each scope. Unsent queued work restores only to that exact scope. Immediately before either external radio or chat handoff, the journal commits an uncertain state; an interruption during a non-idempotent handoff cannot trigger automatic replay on restart. This conservative boundary can leave work uncertain even when delivery did not happen. Uncertain work remains bounded and is never automatically resent or reassigned. One-shot batch permission is not restored: use the route's button after Start. There is no universal broadcast ACK or exactly-once distributed delivery guarantee.

Private Briar work retains the existing protected RouteStore and native transactional operation IDs. Its original contact/radio/key scope remains required. Password-protected Core launch and account unlocking retain their existing requirements.

## Optional remote application proof

Remote PING/PONG is off by default and independent of local Watchdog. Both bridge installations must explicitly enable it and select each other's unicast node. Supported periods are 30 minutes, 1, 2, 4, 6, 12 and 24 hours. It requires compatible PKI firmware (2.5+) and a real cached recipient public key. Missing support is shown as unavailable, without a broadcast fallback.

The application payload is 14 bytes: network-order `!4sBBQ`, magic `MBH1`, kind 1 PING or 2 PONG, application type 1 Bitchat or 2 Briar, and a random 64-bit nonce. It uses PRIVATE_APP port 256, PKI unicast, no routing ACK request and no automatic retry. There is no text, PSK, password or account identity in the payload. Startup/recovery waits a full interval, with no catch-up burst. Ingress is capped at 64 packets, nonce/scope response caches at 256 entries, and PONG responses at one per peer scope per 30 minutes.

Only an encrypted PONG matching the selected sender, local recipient, application type and outstanding nonce within five minutes records application-level evidence. PONG never triggers a reply. Service packets do not enter chats, forwarding queues or the opposite protocol. A missing PONG neither restarts a client nor retries user messages. The display shows the last confirmed time/age, not permanent availability or a human read receipt.

When both ends initiate periodically, a pair generates at most 192 service frames/day at 30 minutes, 96 at 1 hour, 48 at 2 hours, 24 at 4 hours, 16 at 6 hours, 8 at 12 hours or 4 at 24 hours. Each has a 14-byte application payload; radio headers, encryption, hops and ordinary firmware traffic are additional. These counts are arithmetic, not measured battery or airtime results.

## Diagnostics and acceptance limits

The dashboard separates local connection/client readiness, waiting queue items, uncertain handoffs, pending/unconfirmed radio ACKs, explicit failures and capacity rejections. Metrics use existing cached local battery/voltage/channel utilization/airtime and received packet RSSI/SNR, with timestamps or unknown/stale labels. Refreshing the display adds no telemetry request to the mesh. Counts and logs do not contain message bodies or keys.

The one-shot synchronization action belongs to each route and is enabled only while that route runs in once mode. It authorizes a snapshot of waiting work on both configured legs; later arrivals wait for the next click. Automatic/interval scheduling remains separate.

Reproducible checks: `python -m unittest discover -s tests`; `python tools/check_shared_radio.py --client-root OTHER_APP_ROOT`; `python tools/check_supervision_ipc.py --client-root OTHER_APP_ROOT`. The last two use actual Windows processes, authenticated named pipes and inert SDK transports. They cover shared ownership, private priority, cancellation, exact secondary-channel readback, unrelated-slot preservation, final PKI guards, binary service roundtrip, nonce rejection, response throttling and independent cleanup without RF. Native Briar routes and actual frozen EXEs have separate checks.

This preview does not establish 100/1000/10000-user capacity, 24–72-hour unattended operation, battery savings or two-site RF delivery. Those require real deployment measurements. Queue bounds protect process resources; they do not increase LoRa capacity. Existing operating-system sleep preferences remain user-controlled.
