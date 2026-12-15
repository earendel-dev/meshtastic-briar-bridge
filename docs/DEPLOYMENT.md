# meshtastic-briar-bridge

A Windows desktop bridge between Briar and Meshtastic, with independent administrator chats. It integrates the official Briar Core, with reviewed Windows adapters and authenticated loopback IPC.

**Alpha 0.000 · Windows 10/11 x64 · experimental testing release**

**Before deployment: read [speed limits and site-specific radio setup](#speed-capacity-and-setup-for-your-location).**

## Why this bridge exists

A local group can have working phones and Wi-Fi even when there is no Internet
connection. A more distant group may be reachable by Meshtastic. This bridge
connects those two settings: people use Briar on their phones, while a Windows
computer links one chosen conversation to a radio. Each participant does not
need their own Meshtastic device.

The intended uses include a neighborhood coordination point, a campsite or a
field desk where short updates need to travel between local groups. Local Briar
conversation can continue within the group; the operator chooses the forum or
private contact that may cross onto the radio network. A second gateway can
serve another local group where radio coverage and channel configuration permit.

The project keeps participation and forwarding separate. Joining the local
network, becoming a Briar contact, joining a forum and enabling its radio route
are distinct steps. The operator's own conversations remain independent of the
bridge. This makes the sharing boundary visible to the people using it.

## A Wi-Fi meeting point without Internet

```text
Several Android phones running Briar
                 |
       local Wi-Fi access point / router (no Internet required)
                 |
       Windows PC running this bridge
                 |
              USB/COM
                 |
         Meshtastic radio -- radio network -- other radios / gateway
```

1. Provide a local access point: for example, a standalone Wi-Fi router or a
   hotspot that supports local communication without an Internet uplink. Connect
   the Windows computer and participants' phones to its LAN. The bridge does not
   create or configure the access point for you.
2. Enable Wi-Fi/LAN transport in Briar and in this application. Allow the required
   application traffic through the computer's firewall. Avoid guest/client
   isolation that prevents the phones and computer from reaching each other.
3. Add the intended Briar contacts, using mutual nearby QR exchange when offline.
   Create or join a **forum** and share it with those contacts. Connecting to the
   Wi-Fi network alone does not add a Briar contact or grant forum membership.
4. Connect the radio to the PC, preferably through USB/COM. In **Bridge**, select
   that radio, the actual forum and the intended Meshtastic channel; enable
   **Public Bridge** and start it. Internet/Tor is not needed for this local path.
5. Participants use the shared forum for the radio-linked conversation. In
   bidirectional mode, incoming channel text is published back into that forum.
   A separate private route can connect one selected contact to one PKI radio
   recipient at the same time.

Briar's [network overview](https://briarproject.org/how-it-works/) and
[user manual](https://briarproject.org/manual/) explain offline Wi-Fi/Bluetooth
synchronization, mutual contact setup and forum sharing. The access point gathers
local users; it does not extend the radio's bandwidth. Several people can join
the local network, but this preview has no validated large-group capacity figure.
Plan for short coordination messages and radio pacing, not a full-speed chat feed.

In **Settings**, source tag is **off** by default and sender nickname is **on**.
The independent switches can produce `qwen: hello`, `[briar] qwen: hello`,
`[briar] hello` or `hello` in Meshtastic. The reverse direction can use
`[meshtastic]`. Public forwarding includes an origin and fragment marker to help gateways recognize forwarded copies. Briar still
shows the real bridge account as the native forum post's author; the forwarded
nickname is part of its body. Changes apply to new messages.

The gateway reads the text it forwards. Encryption protects each network's own
leg; the bridge is a trust boundary, not an end-to-end encrypted tunnel between
an original Briar author and every radio participant. Tell forum members which
conversation is shared and who can read the selected radio channel.

## Speed, capacity and setup for your location

**Configure and test Meshtastic for the actual deployment site before relying on
this bridge.** A working USB connection only proves that the computer can reach
its radio. It does not establish coverage, capacity or delivery to another site.

### Radio rate is not delivered chat speed

The [official Meshtastic rate table](https://meshtastic.org/docs/overview/radio-settings/#data-rates)
lists these example modem rates, where supported by the hardware and region:

| Preset | Nominal radio rate |
| --- | --- |
| Long Fast | 1.07 kbit/s |
| Medium Fast | 3.52 kbit/s |
| Short Fast | 10.94 kbit/s |

These are theoretical radio rates, not application throughput or a guaranteed
per-user speed. Packet overhead, relaying, other traffic and retransmissions
reduce useful capacity. A faster preset changes the range/link-budget tradeoff;
select it through on-site measurements rather than assuming it is better.

This bridge adds its own limits, visible in `public_bridge.py`, `radio_shared.py`
and `public_queue_store.py`:

- Public RF submissions are spaced by **at least 15 seconds**: at most roughly
  **four public frames per minute per shared radio owner**, under ideal conditions.
  Private traffic has priority and can delay them further.
- Each internal public frame is capped at **220 UTF-8 bytes including its internal
  envelope**. The visible message body has less room. A long message is split into
  several frames, each consuming a send opportunity. Bytes are not characters;
  Cyrillic and emoji use more than one byte per character.
- If the reported channel utilization is **40% or higher**, the public route
  defers RF work. Lower utilization still does not guarantee delivery.
- The public queue holds at most **200 entries**, with a **512 KiB text bound**
  across retained scopes. It can fill; this is not unlimited storage. Interval
  mode batches work but does not bypass radio pacing or add bandwidth.
- Radio broadcasts have no universal receiver acknowledgement. Delays can grow
  from seconds to minutes or longer under load, and packets can be lost. A local
  send confirmation is not confirmation that every participant received it.

A large local Wi-Fi group or a busy phone chat can therefore overwhelm the radio
path. Keep the forwarded conversation focused on short updates. Files, voice and
video are not carried by this public text route. There is no validated maximum
number of users, fixed coverage radius or guaranteed end-to-end latency.

### Prepare each site, not just the application

- Set the radio's region for where it is actually used. Agree on modem preset and
  frequency slot with the intended mesh. The factory preset PSK is public. For a restricted audience, share a fresh random channel key
  with its participants. The software's chat-channel index is not the LoRa
  frequency slot. See [LoRa configuration](https://meshtastic.org/docs/configuration/radio/lora/).
- Choose an antenna for the radio band and a suitable installation position.
  Assess terrain, buildings, antenna height, interference and the intended route.
  Test the actual endpoints rather than extrapolating from a desk test.
- Coordinate roles, hop limits and background position/telemetry traffic. More
  repeaters, hops or transmit power do not automatically improve a crowded mesh.
  Follow [Meshtastic configuration guidance](https://meshtastic.org/docs/configuration/tips/)
  and local spectrum/power/airtime requirements.
- Measure delivery in both directions with representative short messages, then
  test the expected busy period. Observe signal quality, channel utilization,
  queue growth and actual receipt. Reassess after moving a node or changing the
  antenna, preset, channel or number of participants.

The bridge preserves existing radio settings during ordinary startup. It does
not automatically survey the site or tune the mesh for you. Use the Meshtastic
client to prepare the radio configuration, then select and verify it in Bridge.
## Features

- A private route from one authenticated Briar contact to one explicit Meshtastic PKI recipient.
- A separate public route from one selected native Briar forum to one selected Meshtastic channel, including PRIMARY 0.
- Independent direction, automatic/interval/one-shot scheduling and queues for each route.
- A shared authenticated Windows radio owner for both bridge applications using the same explicit COM, BLE or Wi-Fi endpoint.
- Manual primary/reserve radio configurations, local connection recovery, protected exact-identity resume and passive diagnostics.
- Optional application PING/PONG, disabled by default, with a minimum 30-minute interval.
- English by default, with Russian, Simplified Chinese and Persian UI choices. An explicit saved language is retained.

## Installation

[Download the current Windows x64 release](https://github.com/earendel-dev/meshtastic-briar-bridge/releases). For a private repository, sign in to GitHub first. The portable EXE runs without Python.

Close the previous instance normally before opening the new EXE. Updating does not require **Wipe** or account recreation. Existing profile directories, cryptographic identities, contacts, notes and saved settings retain their original storage and protection identifiers. Only public product names and distribution filenames changed.

## Getting started

1. Add a Briar contact through mutual nearby QR scans or mutual remote links. For a public route, create or join a native forum and invite its participants. A private route and a forum route have independent selections.
2. On **Bridge**, find the intended Meshtastic radio using COM, Wi-Fi or Bluetooth. Refresh its channels and recipients, then explicitly use that configuration.
3. Select a private recipient or a public channel on the node card and click Use for bridge. The matching source controls become available. Start requires one complete route. Select PRIMARY 0 or another enabled channel for public forwarding.
4. Read the header's specific missing requirements. **Start bridge** becomes available when the same requirements used by startup are satisfied.
5. Start the bridge. **Stop bridge** pauses forwarding while administrator clients remain available. A one-shot action applies only to its running route in once mode.

Participant names are display values, not authorization identifiers. Reordered lists preserve stable identities. Administrator chat composers do not automatically become forwarding sources.

## Radio and channel configuration

Primary and reserve cards own independent endpoints, private recipients and public channels. Reserve is off by default and remains visible with disabled fields. Stop, refresh and explicitly use a configuration before switching. Old or uncertain work is never reassigned to another node.

Create suggests an editable `MeshNNNN` name and a random channel PSK in one free secondary slot. Delete confirms the actual radio and secondary channel, disables only that slot, requests readback and verifies the other slots. Primary channels cannot be deleted here. No channel is created merely by enabling reserve.

Prefer USB/COM or Wi-Fi for continuous operation. BLE availability depends on radio firmware, pairing and power settings; discovery alone is not connection evidence. The local Wi-Fi PhoneAPI connection is unencrypted and belongs on a trusted network. The application does not silently change radio power, firmware, transport or security settings.

## Contact recovery

If a contact was removed from Briar on a phone, remove the matching old contact in this application before adding it again. An existing contact is not automatically deleted because it is offline.

When Core identifies a duplicate, **Remove and Add Again** resolves its exact author ID, displays that identity and the local-conversation deletion warning, and requires confirmation. Cancel preserves the contact and draft. Nearby setup requires a fresh mutual QR exchange; remote setup retains its link and alias. If Core cannot establish a duplicate identity, the application explains the limitation instead of guessing from a nickname.

## Diagnostics and recovery

The header lists all unmet requirements independently for each enabled mode and reports startup failures. Technical diagnostics use English event codes, bounded counters, channel indices and masked identity fields. They omit private messages, passwords, tokens and keys. User-facing messages follow the selected language.

Watchdog controls local reconnection. Resume requires a previously started route and the same local node, recipient key and channel fingerprint; explicit Stop cancels it. Remote PING/PONG is a separate opt-in PKI service and never retries user messages.

Unsent public work is protected in a bounded per-profile journal. Before either external handoff, an uncertain state is committed. Uncertain work is never automatically replayed after a crash. Briar requires its encrypted native account database. Deleting a contact removes its local conversation after confirmation. Phone-side deletion is not reliably distinguishable from ordinary disconnection. Nearby duplicate detection provides an exact authenticated author; a remote link for a nearby contact may not reveal a duplicate before authentication.

## Building from source

Windows release builds require Python 3.14.10 or later. Use a maintained
interpreter from the official Python distribution. Add new release source files
to the Git index before building. The fingerprint and source archive use the
tracked file set.

```powershell
python -m venv .venv
.venv\Scripts\python.exe -m pip install --only-binary=:all: --upgrade pip==26.3
.venv\Scripts\python.exe -m pip install -r requirements-build.txt
python -X utf8 tools/bootstrap.py --build-exe
python -X utf8 -m unittest discover -s tests
python -X utf8 tools/check_language.py --history
```

Build from the repository root with the activated environment, or use its Python path explicitly. Build tools verify pinned public dependencies and use controlled DLL paths. `tools/package_release.py` rejects source changes after compilation and checks source/history language. Release source archives include tests and required notices; the Briar archive also includes the corresponding pinned Core source. Owner-only AI guides and runtime profiles are excluded.

## Testing and known limitations

See [stabilization checks](STABILIZATION.md), [public routing](PUBLIC_BRIDGE.md) and [recovery and storage boundaries](AUTONOMY.md). Source tests, real native Core synchronization, frozen executable checks, SDK handoff, radio ACK and phone receipt are different evidence levels.

This preview does not guarantee a particular range, battery saving, large-user capacity, 24/7 stability, universal broadcast ACK or exactly-once delivery. Encryption terminates at the trusted bridge. An uncertain handoff can require manual investigation; it does not prove delivery or failure.

## License

See [LICENSE](../LICENSE) and the retained third-party notices and license files. Upstream authorship and corresponding-source requirements remain unchanged.
