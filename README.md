# meshtastic-briar-bridge

Connect Briar communities to a Meshtastic radio network through a Windows computer running the official Briar Core codebase with Windows integration patches. A local Wi-Fi access point can gather phone users without Internet; the gateway supplies the radio. Private and forum routes are independent.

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
