# Third-party notices

Meshtastic Briar Bridge integrates the official Briar core under GPL-3.0-or-later. The pinned upstream revision is recorded in `data/runtime_manifest.json`. Local Kotlin and Java changes are in `backend/overrides`; the checked integration transformations are in `tools/integrate_backend.py`. The official Briar Desktop project is an architectural reference; no Desktop UI implementation is included.

Selected Python radio, interface and protected-storage utilities are adapted from MeshBridge. Their original MIT notice is retained in `licenses/MeshBridge-MIT.txt`. New application code is distributed under GPL-3.0-or-later. Upstream notices in source files remain applicable.

The portable runtime is Eclipse Temurin OpenJDK, with its generated module notices retained under `vendor/runtime/legal` in distributions. The runtime is built from the exact hash-pinned JDK specified in `data/runtime_manifest.json`. OpenJDK source is available from the corresponding [Temurin release](https://github.com/adoptium/temurin17-binaries/releases); the development JDK also contains `lib/src.zip`.

The [Tor Expert Bundle 16.0.3](https://dist.torproject.org/torbrowser/16.0.3/) is verified using its detached signature and pinned authority. The Windows Tor executable reports GPL-3.0 for its build. The distribution includes the bundle's component notices. The signed version and per-file digests are recorded in `data/tor_bundle.json`. See the [Tor 0.4.9.17 source](https://dist.torproject.org/tor-0.4.9.17.tar.gz) and the [corresponding build recipes](https://gitlab.torproject.org/tpo/applications/tor-browser-build/-/tree/39daa983dc1326f50905bca856ab273a4bb0c7ca).

Python dependencies retain their respective licenses. PySide6 uses Qt for Python under the applicable open-source terms; the distribution includes its license material. This application is not an official Briar or Meshtastic release.


## Geist Mono interface font

The Bitchat appearance uses the Geist Mono family bundled by official Bitchat Android. Unmodified font files are pinned in `data/fonts/font_manifest.json`; their SIL Open Font License is included as `data/fonts/OFL.txt`. The font is bundled for offline use.

The Windows startup indicator uses PyInstaller and the Tcl/Tk libraries supplied with Python. Their license.terms files are embedded in the Tcl/Tk 9 runtime.
