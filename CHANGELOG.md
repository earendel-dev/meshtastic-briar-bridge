# Changelog

## Alpha 0.000 security and stability refresh

- Require a visible, applied radio card and a complete route before enabling Start. Display the exact restored destinations and sources with check marks.

- Require private-route confirmation for combined starts and while the public route is running. Freeze forwarding when the selected recipient key changes or Stop wins a startup race.
- Bound radio callbacks before they reach the asyncio loop and validate incoming private text and packet identity before retaining it.
- Preserve disabled route choices during recovery and show the missing recipient or channel in the bridge controls.
- Keep contact actions and chat polling usable after temporary loss of Briar Core. Release closed dialogs that display retained messages.
- Update the signed Tor Expert Bundle to 16.0.3.
- Keep the optional source tag consistent in both forwarding directions and add `[bridge]` to new desktop messages when it fits.
- Show the published SHA-256 for a rebuild with the same version and finish deferred shutdown when a release response cannot be parsed.

## 0.0.0-preview.23 — Alpha 1 — 2026-11-29

- Update the Internet diagram with one remote Meshtastic node and its phone client.
- Move language and theme into Settings and add category-specific desktop notifications.
- Apply the sender-nickname preference to desktop-composed messages and count the transmitted UTF-8 bytes.
- Filter the bounded journal and export anonymous, versioned JSON alongside the existing TXT export.
- Check compatible GitHub releases on demand and on ordinary exit, with SHA-256 verification for manual updates.

## 0.0.0-preview.19 — 2026-11-25

- Fix startup after selecting PRIMARY 0 or another channel from a previously cached radio list; keep displayed and internal route selections synchronized.
- Use one mode-aware requirements predicate for header status, Start availability and startup validation. Report separate missing conditions and actual startup failures.
- Preserve forum and recipient identities across list refreshes and contact selection, and correct private-card roster geometry.
- Expose authenticated duplicate-contact reasons and explicit confirmed recovery in Briar, preserving cancellation and unrelated contacts, notes, forums and account identity.
- Standardize product, window, tray and PE metadata names. Keep stable EXE filenames and preserve legacy storage and protocol identifiers.
- Separate UI translations from program logic; enforce English source, history and publication metadata in CI and release preparation.
- Add PRIMARY 0, contact recovery, language-boundary and native three-account stabilization regressions.

This is a stabilization release. Physical acceptance and remaining deployment limits are reported separately from automated checks.
