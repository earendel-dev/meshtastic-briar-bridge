"""Verify legacy account migration against real Core without phones or network traffic."""
import asyncio
from pathlib import Path
import secrets
import sys
from types import SimpleNamespace

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from app_profile import AppProfile
from briar_backend import BriarBackend, BackendError
from bridge_engine import BridgeEngine


async def main():
    """Exercise old/new login, journal interruption and identity retention in isolated data."""
    profile = AppProfile(ROOT / 'work' / ('password-check-' + secrets.token_hex(6)))
    profile.load()
    profile.values.update(account_password='1234567890', lan=False, bluetooth=False, internet=False)
    profile.save()
    backend = BriarBackend(ROOT, profile.account)
    try:
        initial = await backend.start(profile.values['nickname'], '1234567890',
                                      lan=False, bluetooth=False, internet=False)
        identity = initial['authorId']
        await backend.stop()
        profile.values['author_id'] = identity
        profile.save()
        target, old = profile.account_credentials()
        keys = list(profile.account.rglob('db.key')) + list(profile.account.rglob('db.key.bak'))
        assert len(keys) == 2
        original = {p: p.read_bytes() for p in keys}
        # Simulate native rotation followed by process loss before profile confirmation.
        rotated = await backend.start(profile.values['nickname'], target, previous_password=old,
                                      lan=False, bluetooth=False, internet=False)
        assert rotated['authorId'] == identity
        await backend.stop()
        assert all(p.read_bytes() != original[p] for p in keys)
        assert keys[0].read_bytes() == keys[1].read_bytes()
        reopened = AppProfile(profile.directory); reopened.load()
        state = SimpleNamespace(profile=reopened, backend=backend, active=False)
        recovered = await BridgeEngine._open_backend(state)
        assert recovered['authorId'] == identity
        assert reopened.account_credentials() == (target, None)
        assert 'pending_account_password' not in reopened.values
        await backend.stop()
        # The former password must no longer unlock the unchanged native account.
        try:
            await backend.start(reopened.values['nickname'], old,
                                lan=False, bluetooth=False, internet=False)
        except BackendError:
            pass
        else:
            raise AssertionError('Legacy native password still accepted')
        final = await backend.start(reopened.values['nickname'], target,
                                    lan=False, bluetooth=False, internet=False)
        assert final['authorId'] == identity
        await backend.stop()
        reopened.close()
        print('Native password migration, both key files, interrupted confirmation, identity and old-password rejection passed')
    finally:
        await backend.stop()
        profile.wipe()


if __name__ == '__main__':
    asyncio.run(main())
