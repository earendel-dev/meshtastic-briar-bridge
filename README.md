# meshtastic-briar-bridge

**Community Backup Communication Gateway — Briar ↔ Meshtastic**

A supplementary, low-bandwidth text communication option for small villages, hamlets, remote farms and other small rural communities when conventional communications are unavailable.

Residents use standard Briar mobile applications over local Wi-Fi/LAN or Bluetooth where supported. A Windows gateway running the official Briar Core codebase with Windows integration patches connects their selected conversations to a standard Meshtastic radio network. Each phone user does not need an individual LoRa radio. Public and private routes are independent.

## Intended use

- Short community notices, local coordination, welfare check-ins and updates on roads, supplies or restoration of services.
- A shared access point for a small settlement, with optional additional gateways in neighboring communities within reach of the same Meshtastic network.
- A supplementary communication path during outages of cellular networks or Internet services, or when conventional two-way radios or satellite communications are unavailable.

One gateway can operate independently; a second gateway is not required for access to Meshtastic. Additional gateways are optional. Use the original mobile applications and standard Meshtastic firmware. Nearby operation does not require Internet access or a central server. Optional Internet and Tor functions require Internet connectivity.

Plan and test the installation in advance, including local coverage, compatible radio settings, operator access and backup power for the gateway, radio, local network equipment and phones.

**This is an experimental backup text gateway, not a certified emergency communication system or a replacement for cellular, voice radio, satellite or professional emergency services.** Delivery, coverage, capacity and continuous operation are not guaranteed. Do not rely on it as the sole means of obtaining emergency assistance.

## ⚠️ SECURITY & PRIVACY WARNING

> [!WARNING]
> Read this section before downloading, installing, or using the bridge.

### 1. The bridge is a trust boundary

The Windows bridge receives messages from the selected Briar contact
or forum. The bridge process can read forwarded message text in plaintext. It
passes the text to the Meshtastic radio for transmission. The private route
addresses a specific recipient node and encrypts the message using Meshtastic
PKI. An encrypted public route uses the selected channel's shared key. Anyone
with that key can read the messages. An open channel carries the payload unencrypted. In the
reverse direction, the radio hands readable text to the bridge for forwarding to
Briar. [Meshtastic encryption](https://meshtastic.org/docs/overview/encryption/)

**End-to-end encryption does not carry over from the original sender to the final
recipient across the Briar and Meshtastic networks.** The bridge handles the
message as an endpoint and sends a new message on the destination network.
Treat the Windows computer, its operating system, its operator, and anyone with
access to the running bridge process as trusted.

### 2. Meshtastic radio metadata is visible

Even when the payload is encrypted, a passive observer with suitable radio
equipment can detect transmissions, measure their timing, duration and signal
characteristics, and observe packet sizes, traffic volume and repeated packets.

Depending on the packet type and radio firmware version, the unencrypted
Meshtastic LoRa header can expose these values.

- Sender and destination node IDs (`from`, `to`), including a broadcast destination.
- Packet ID (`id`).
- Channel hash (`channel`) for channel traffic.
- Remaining and original hop limits (`hop_limit`, `hop_start`).
- Short routing hints for the next hop and the transmitting node (`next_hop`,
  `relay_node`), when provided.
- Acknowledgment request flag (`want_ack`).

RSSI (received signal strength indication) and SNR (signal-to-noise ratio) are
measurements made by the receiving equipment. They are separate from the
over-the-air header. [Meshtastic radio packet format](https://meshtastic.org/docs/overview/mesh-algo/#layer-1-unreliable-zero-hop-messaging)

### 3. Radio direction finding and physical location

**Message encryption leaves radio emissions detectable and offers no protection
against radio direction finding.** With suitable equipment, including directional
antennas, an observer can estimate the direction of a transmitter. Repeated
transmissions and measurements from multiple locations may allow the observer to
locate the device. Accuracy depends on the equipment, terrain, transmitter power,
signal propagation, and the number of observation points.

### 4. Traffic analysis and activity correlation

Without decrypting messages, an observer can use transmission timing, volume,
repeated packets and visible routing hints to infer which nodes appear active or
quiet, correlate activity across nodes, and estimate how often they communicate.
That may reveal patterns or suggest a tentative map of which nodes interact.
These are inferences from metadata. They may be incomplete and cannot by
themselves reliably identify the people involved or establish what they said.

### 5. No guarantee of anonymity

Using Briar with Meshtastic gives no guarantee of anonymity or of protection
against radio detection, direction finding, traffic analysis or correlation of
node activity. **Do not rely on this bridge for physical safety or to conceal
your location or the fact that you are communicating.**

### 6. Security recommendations

- Keep confidential messages off open channels and channels that use the factory
  preset key. The factory key is public.
- For private messages, address an individual node using Meshtastic PKI and verify
  the recipient's public key through a trusted channel.
- Share location coordinates and telemetry only when needed.
- Run the bridge only on a trusted computer and restrict access to it.
- Restrict access to logs, backups, and application data.
- Where supported, connect the bridge to the radio over USB/COM or a trusted,
  isolated local network. The Meshtastic Wi-Fi client link can carry decrypted text.

**Use the bridge only if you can trust the computer with the forwarded text and
accept that radio metadata can remain visible even when the content is encrypted.**

**Alpha 0.000 · Windows x64**

[Download](https://github.com/earendel-dev/meshtastic-briar-bridge/releases) · [Setup and deployment](docs/DEPLOYMENT.md)

## Connection options

![Briar groups using Wi-Fi/LAN or Bluetooth, Windows bridges, two additional Meshtastic nodes with native phone clients, and independent public/private routes](docs/images/connections.png)

Briar supports nearby Wi-Fi/LAN and Bluetooth where the device and platform support them. Add contacts and grant forum membership in Briar. The diagram illustrates connection options and optional Meshtastic participants.

Use USB/COM or a trusted LAN for the local radio link. Meshtastic Wi-Fi PhoneAPI carries decrypted traffic over the LAN. Anyone using the factory preset channel key can read messages on that channel.

## Internet and Tor

![Briar native synchronization over Tor can feed an explicitly selected and authorized bridge route](docs/images/briar-tor.png)

Briar synchronizes contacts and forums over Tor between Briar endpoints. The Windows gateway forwards the selected source over the independently configured Meshtastic route. Tor needs Internet; nearby LAN/Bluetooth paths do not. This does not provide Internet access over LoRa.

## Important limits

- Public RF submissions are at least **15 seconds apart**: at most about **four frames/minute**, before other delays. Long messages use several frames.
- Public forwarding frames are limited to **220 UTF-8 bytes including the envelope**. Cyrillic and emoji use multiple bytes per character.
- Public RF work defers at reported channel utilization of **40% or above**. The public queue is bounded by **200 entries and 512 KiB**.
- **Configure Meshtastic for the actual site:** region, modem preset, frequency slot, channel/PSK, antenna and node placement. Test both directions and expected load. More phone users do not add radio capacity. See [rate examples and the site checklist](docs/DEPLOYMENT.md#speed-capacity-and-setup-for-your-location).
- Delays and losses are possible. Local submission does not prove participant receipt. The Windows gateway reads text before re-encrypting it for the next protocol.

## Start

1. Add contacts through mutual QR exchange or remote links. Create/join a forum and invite participants for public forwarding.
2. Find the radio and refresh its channels and recipients. Select the PKI recipient, channel, or both on its radio card, then click **Use for bridge**.
3. Select the Briar contact for **Private Bridge** or the native forum for **Public Bridge**. Enable and configure each route you want to use. Each route has its own direction and automatic, interval or one-shot schedule. A complete route can start while an incomplete route stays inactive.
4. Check the readiness instructions in the header and click **Start bridge**. **Stop bridge** pauses forwarding. Administrator chats operate independently of forwarding.

The Bridge tab lists the applied radio and each complete route with a check mark. After changing the radio card, click **Use for bridge** to apply the new choices. A saved running route is shown with its checked contact, forum and radio destinations after its identities have been verified. Saved drafts need confirmation on the radio card before Start is available. **Auto-start saved bridge** starts the last running route after verification when you reopen the application, without clicking **Use for bridge** again. Stop cancels the saved start.

The source tag is off and the nickname is on by default. The gateway remains the native author of forwarded forum posts. Updating keeps the existing profile. If the two bridges share a radio, close both applications and update both before reconnecting.

[Detailed setup and build](docs/DEPLOYMENT.md) · [Routing](docs/PUBLIC_BRIDGE.md) · [Recovery](docs/AUTONOMY.md) · [Testing](docs/STABILIZATION.md) · [Image sources](docs/images/SOURCES.md) · [License](LICENSE)

## Desktop settings, updates and diagnostics

**Settings** contains language, theme, Windows sign-in startup, tray behavior,
notification switches and application updates. **Show source tag** adds `[briar]`
or `[meshtastic]` to newly queued forwarded text and `[bridge]` to text sent from
the desktop chat views. **Show sender nickname** controls the nickname independently.
The Meshtastic chat allows 200 UTF-8 bytes including any added tag and nickname.
The counter shows the available text budget. If a draft exceeds it, the Send
button is disabled and the draft stays available to edit. Previously queued
text keeps its original presentation. Public forwarding splits long messages
into UTF-8 packets of up to 220 bytes, including enabled attribution.
Meshtastic receives the readable text and can display the parts separately.

**Contacts** includes discovered participants alongside saved contacts. A saved
contact can be deleted while its phone is offline. **Delete contacts by age**
uses the added date and a 1–30 day threshold. An explicit confirmation removes
eligible saved contacts even when a search filter is active. Rows with an
unknown added date remain available for individual deletion.

Only available participants appear as private bridge choices. In **Bridge →
Diagnostics**, **Restart Bluetooth** attempts a Windows adapter restart after
confirmation. **Open Windows Bluetooth settings** gives direct access when
Windows restricts adapter control.

In **Contacts**, choose a
participant or a Meshtastic node ID and use **Block forwarding**. A block removes
its retained public work, including past items that would otherwise become
eligible after unblocking. Starting a public route on an open or preset-key
channel requires confirmation for that source and radio channel. **Review
public queue** on the Bridge tab shows pending, uncertain and size-rejected items.
Discard is explicit. An explicit retry of an uncertain handoff can produce a copy.

**Application updates** reads GitHub Releases over HTTPS through a connected,
application-owned Tor session. New installations leave the automatic check on
normal exit disabled. For private releases, click **Open GitHub Releases in browser**
and sign in there. The browser uses its own network settings.

This security refresh keeps the Alpha 0.000 version label. Download the current
EXE and compare its SHA-256 with the current release checksum file, even if
your installed copy already displays Alpha 0.000.

Download the portable EXE to a separate location. If the app retrieves the
release metadata, use **Verify downloaded file** to check the published SHA-256.
For a private release, download `SHA256SUMS.txt` from the same release and compare
it with `Get-FileHash -Algorithm SHA256 .\meshtastic-briar-bridge.exe` in PowerShell.
Install the unsigned build manually after its hash matches. Close the bridge,
keep a copy of the previous EXE, and replace it at the original path so Windows
sign-in startup keeps working. Keep the profile directory in place.

**Journal** supports category filters, the existing TXT export and a versioned
UTF-8 JSON export for the selected category. JSON contains diagnostic event
types, levels and timestamps. It omits message text, secrets and contact
identifiers. The in-memory journal rotates its oldest records at capacity.
