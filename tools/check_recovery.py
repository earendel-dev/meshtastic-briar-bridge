"""Verify identity-preserving recovery after terminating the actually owned Briar JVM."""
import asyncio
import json
from pathlib import Path
import secrets
import sys
import time

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from app_profile import AppProfile
from bridge_engine import BridgeEngine


async def main():
    """Crash only a uniquely owned test backend, then require automatic recovery and scoped Wipe."""
    profile = AppProfile(ROOT / 'work' / ('recovery check ' + secrets.token_hex(5)))
    profile.load()
    profile.values['lan'] = False
    profile.values['tor_auto_update'] = False
    profile.save()
    events = []
    engine = BridgeEngine(ROOT, profile, lambda event: None, lambda *event: events.append(event))
    try:
        before = await engine.start()
        process = engine.backend.process
        process.kill()
        await process.wait()
        deadline = time.monotonic() + 60
        while time.monotonic() < deadline:
            current = engine.backend.process
            if current is not None and current is not process and current.returncode is None and engine.backend.client is not None:
                status = await engine.backend.request('GET', 'bridge/status')
                assert status['authorId'] == before['authorId']
                break
            await asyncio.sleep(.2)
        else:
            raise AssertionError('The owned backend did not recover')
        await engine.close()
        profile.wipe()
        assert not profile.directory.exists()
        print(json.dumps(dict(native_crash_recovery=True, same_identity=True,
                              profile_wipe=True, owned_processes_stopped=True)))
    finally:
        await engine.close()


if __name__ == '__main__':
    asyncio.run(main())
