# Briar ↔ Meshtastic

## 1. Security first

> [!WARNING]
> **No end-to-end encryption across the bridge, even in private mode.**
> The bridge handles plaintext during forwarding. An optional password protects the saved profile. An unlocked session can display private messages.

- [Radio headers](https://meshtastic.org/docs/overview/mesh-algo/) reveal sender and recipient node IDs or a broadcast address. Radio direction finding can locate the transmitter.
- Anyone with the channel key can read channel messages. The default key is public. Nicknames are included by default.

## 2. Backup messaging for homes and small villages

One person puts a Meshtastic radio in a high spot and runs the bridge on a Windows PC. Participants on the local Wi-Fi network share that radio using the standard Briar app. Forwarding short text saves airtime without changing the phone app.

## 3. How it works

![Briar phones and a Windows bridge at each site, linked by Meshtastic radios](docs/images/connections.png)

*The middle nodes are optional if the two sites have direct radio contact.*

| Mode | Briar | Meshtastic |
| --- | --- | --- |
| **Private Bridge** | One verified contact | One remote node (PKI) |
| **Public Bridge** | Selected Briar forum (group chat) | One channel |
| **Both enabled** | Independent routes | Separate destinations |

## 4. Start

1. [Download the Windows x64 alpha](https://github.com/earendel-dev/meshtastic-briar-bridge/releases/download/v0.0.0-alpha.0/meshtastic-briar-bridge.exe). Run it and connect your [configured radio](docs/DEPLOYMENT.md) by USB or over a trusted LAN.
2. Enable LAN sync on the same Wi-Fi network. Add contacts by QR code and invite group members to the selected forum.
3. Select the recipient, channel or both. Click **Use for bridge**. Enable one or both routes, select their sources and click **Start bridge**.

## 5. Administrator controls

Administrators can send messages even when forwarding is stopped.

- **Briar.** Send a private message to a contact or post to a forum.
- **Meshtastic.** Use the bridge radio or another available radio to message one node directly or broadcast to a channel.
- **Contacts.** Add or remove local contacts. Block or unblock forwarding through this bridge for individual users or nodes.
- **Bridge.** Start or stop forwarding, choose the direction for each route and [switch manually to a reserve radio](docs/AUTONOMY.md#primary-and-reserve).
- **Journal.** View and filter connection events, forwarding activity and errors.
