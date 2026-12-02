# Preview.1 acceptance

The application is a bridge first. Only an explicitly started Bridge route forwards messages; administrator tabs operate independently.

## Verified locally

- Offline Windows suite: encrypted profiles, route separation, consent state, retry semantics, QR byte preservation, language switching and seeded GUI interaction.
- Native backend: authenticated loopback API, bounded requests, all eight transport-permission combinations, revocation, identity-preserving restart and owned-child cleanup.
- Two independent native accounts: official nearby BQP contact exchange and LAN private delivery; forum invitation and synchronization; idempotent forum publishing; forum/radio routing in both directions; selected-author blog forwarding; frozen queue isolation. The radio in this check is a non-transmitting fixture.
- Physical phones: two nearby contacts added through mutual QR scanning. One phone received a Bluetooth-only private message and returned nine private messages during a dedicated test. The second contact connected after joining the same LAN; Bluetooth-only operation with that phone is not established by this result.
- Native Windows Bluetooth adapter: packed ABI, GUID layout, twelve SDP register/remove cycles, idle accept, cancellation and preservation of the Winsock error code.
- Native version negotiation: 10,000 same-clock role cases. Role-dependent timestamp parity avoids identical control-message IDs between otherwise identical bridge clients without changing Briar wire formats.
- Real frozen executable: component integrity, native binary QR, Qt cards, dirty Apply state, native startup, process cleanup and scoped profile Wipe.

## Limits

These results do not establish year-long reliability, universal phone compatibility or a successful complete two-site Briar-to-LoRa deployment. Meshtastic Bluetooth and COM pairing have not been tested against physical radios. Source-level checks and fixtures do not prove RF delivery. Participant receipt is distinct from SDK handoff and radio acknowledgment.

Phone nicknames, addresses, account databases and raw hardware logs are intentionally excluded from the source distribution. Diagnostic fixtures use isolated temporary accounts. Native tests can require Windows firewall approval for the Java executable used by that test.

## Commands

```powershell
python -X utf8 -m unittest discover -s tests -v
python -X utf8 tools/check_source.py
python -X utf8 tools/check_native_backend.py
python -X utf8 tools/check_native_nearby.py
python -X utf8 tools/check_native_routes.py
python -X utf8 tools/check_recovery.py
python -X utf8 tools/check_gui.py
python -X utf8 tools/check_frozen.py var/dist/meshtastic-briar-bridge.exe
python -X utf8 tools/package_release.py
```
