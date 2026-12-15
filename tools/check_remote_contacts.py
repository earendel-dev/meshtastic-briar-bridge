"""Check actual native remote-link creation and duplicate handling without starting Tor."""
import asyncio
import json
from pathlib import Path
import secrets
import sys

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from briar_backend import BriarBackend
from remote_contacts import RemoteContactError


async def main():
    """Use two real isolated offline accounts; never submit a third-party contact request."""
    scope = ROOT / 'work' / ('remote-contact-check-' + secrets.token_hex(5))
    first, second = BriarBackend(ROOT, scope / 'first'), BriarBackend(ROOT, scope / 'second')
    try:
        await asyncio.gather(first.start('ContactA', secrets.token_urlsafe(40), lan=False, bluetooth=False, internet=False),
                             second.start('ContactB', secrets.token_urlsafe(40), lan=False, bluetooth=False, internet=False))
        a, b = await asyncio.gather(first.request('GET', 'contacts/add/link'), second.request('GET', 'contacts/add/link'))
        await first.add_remote_contact(b['link'], 'Remote test contact')
        pending = await first.request('GET', 'contacts/add/pending')
        assert len(pending) == 1
        for link, reason in ((b['link'], 'remote_already_pending'), (a['link'], 'remote_own_link')):
            try:
                await first.add_remote_contact(link, 'Remote test contact')
            except RemoteContactError as error:
                assert error.code == reason
            else:
                raise AssertionError('Native duplicate/self-link boundary did not reject the request')
        assert len(await first.request('GET', 'contacts/add/pending')) == 1
        assert (await first.request('GET', 'bridge/status'))['tor'] != 'CONNECTED'
        print(json.dumps(dict(native_link_accepted=True, pending_count=1, duplicate_specific=True,
                              own_link_rejected=True, internet_started=False)))
    finally:
        await asyncio.gather(first.stop(), second.stop())


if __name__ == '__main__':
    asyncio.run(main())
