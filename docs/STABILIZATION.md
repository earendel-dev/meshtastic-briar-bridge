# Stabilization boundaries and reproducible checks

The cached-choice defect occurred because the hidden route selector was reconciled only when a list signature changed. A node-card activation could change the selected index without changing the list, leaving the visible PRIMARY 0 choice disconnected from startup settings. `gui/public_controls.py` now reconciles stable identities independently of list replacement and preserves explicit zero versus missing values.

`bridge_readiness.py` supplies the same requirements predicate for header text, button availability and startup entry points. Enabled private/public modes validate independently. Forum and channel failures have separate reasons. Backend identity, PKI and final-handoff checks remain active.

The Briar private contact roster occupies a complete form row with a usable minimum height. Direction and scheduling labels follow it. `bridge_diagnostics.py` restricts dynamic technical fields to bounded English states, indices and correlation hashes; raw contact names, endpoints, credentials and message bodies are excluded.

Native nearby duplicate detection catches the official ContactExistsException and returns the authenticated public author ID over existing local IPC. GUI recovery resolves the current contact by that ID and confirms removal of its local conversation before retrying. Cancellation, changed input and stale IDs cannot authorize another contact's deletion. Phone-side deletion is not inferred from silence. A remote link for a contact originally added nearby may not identify that contact before an authenticated exchange; the UI keeps conditional guidance rather than claiming otherwise.

Product names and public EXE filenames are canonical lowercase repository names. `tools/windows_version.py` embeds version metadata. Legacy profile directories, encryption contexts, single-instance names and IPC identifiers are intentionally retained for compatibility. No rename requires a new account or key.

Run `python -X utf8 -m unittest discover -s tests`. New tests cover cached PRIMARY 0 activation, independent mode requirements, exact-author deletion confirmation, cancellation, retained drafts, changed-link revocation and language gates. `tools/check_language.py --history --remote` checks source, paths, explicit UI-resource boundaries, available Git history and project-owned GitHub metadata; it does not rename personal account information.

For Briar, `python -X utf8 tools/check_bridge_stabilization.py` runs three isolated real native Core accounts with LAN only, two verified counterparties and a forum created by the bridge account. It verifies both public legs on PRIMARY 0 through an inert radio sink, an independent private route, duplicate nearby recovery, mutual re-addition and preservation of the unrelated contact/note/forum/account identity. It does not contact physical phones or transmit RF. Native radio pacing remains in force.

Cross-process shared-radio and service acceptance uses `tools/check_shared_radio.py` and `tools/check_supervision_ipc.py` with the other application's module root. Actual frozen checks must also pass before publication. Native fixtures, physical radio ACKs and observed phone messages are recorded separately in the final acceptance report.

The final publication policy is one active tag, one prerelease and one public EXE per application. Matching source/checksum assets preserve distribution and verification requirements. Previous history is backed up separately before active references are replaced. Removing owned references cannot erase third-party clones or external caches.
