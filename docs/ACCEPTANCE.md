# Release checks

Run these checks in a dedicated test environment. Native checks require the documented runtime components.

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
