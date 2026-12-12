# Test levels

Run the offline suite on Windows 10/11 with the pinned Python dependencies:

```powershell
python -X utf8 -m unittest discover -s tests -v
python -X utf8 tools/check_source.py
```

The suite uses real Windows DPAPI for protected-profile tests and deterministic protocol adapters for routing/cancellation cases. It does not pair Bluetooth devices or send public radio traffic.

Transport policy regressions cover pending Connect versus internet revocation, explicit reconnection after re-enabling permission, saved/pending GUI choices and profile-write rollback. The native backend check also exercises all eight Wi-Fi/Bluetooth/internet permission combinations and verifies that internet revocation blocks direct native Tor-enable requests. No test treats an unavailable Windows Briar Bluetooth plugin as a working connection.

Native acceptance requires the public components prepared by `tools/bootstrap.py`:

```powershell
python -X utf8 tools/check_native_backend.py
python -X utf8 tools/check_recovery.py
python -X utf8 tools/check_gui.py
python -X utf8 tools/check_native_exchange.py
```

The exchange check uses two owned temporary accounts with LAN disabled and an explicit Tor/Snowflake connection. It exercises actual contact establishment, native private message delivery, author-bound reads, idempotent retry, authenticated events and native forum synchronization. Internet availability affects this test; a failure is not converted into a simulated success.

Nearby Bluetooth has a Windows-specific stream regression. Run `python -X utf8 tools/check_windows_bluetooth.py` after building the native backend. It compiles both native smoke harnesses against that exact JAR and runs them with finite process deadlines. The stream check uses TCP loopback Winsock handles to test the same socket/stream implementation without a phone: queued bytes must become visible to BQP's `available()` polling without being consumed. This is distinct from real RFCOMM/SDP adapter checks and mutual QR/private-message acceptance with an actual Android phone. Test both BQP roles; repeated success in one role is insufficient.

The GUI distribution is checked separately:

```powershell
python -X utf8 tools/check_frozen.py var/dist/meshtastic-briar-bridge.exe
```

`tools/check_radio_link.py` accepts two explicitly supplied owner-controlled radio endpoints. It sends private PKI packets only. Running it requires deliberate hardware authorization and reachable devices. A failed connection proves no radio delivery. Native tests are not a substitute for an actual Briar phone contact exchange.

Temporary native account fixtures live under ignored `work/`; the packaged self-check uses a separate disposable profile and removes it after shutdown. Runtime profiles, raw hardware logs and build caches are not committed or shipped as source test fixtures.

The GUI lifecycle matrix clicks Start/Stop for all nine private policies and checks endpoint locks and independent administrator composers. The seeded chaos case performs 1,000 mixed operations. Async barrier tests revoke permission during the last radio snapshot and deselect a radio during bridge startup; messages must remain queued with no SDK handoff. Markup-like administrator content is treated as plain text.

Administrator radio tests replace only device discovery and SDK construction. They verify one shared connection with the actual bridge adapter, independent radio/conversation histories, PKI key changes, public destination arguments, ACK/uncertain states, terminal cleanup during connect and 1,000 mixed actions on the new card. No fixture sends RF traffic.

Private-route regressions reject forum and blog inputs. Independent Public Bridge regressions cover explicitly selected native forums and exclude blogs. Migration preserves protected legacy queues and account identity.
