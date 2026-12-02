"""Exercise the real embedded Briar core without contacting a phone or a radio."""
from __future__ import annotations

import asyncio
import json
import itertools
from pathlib import Path
import secrets
import sys
import time

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

import httpx
import psutil

from briar_backend import BriarBackend


async def main():
    """Verify local auth, offline policy, restart identity and child-process cleanup."""
    account = ROOT / 'work' / ('native check ' + secrets.token_hex(5))
    backend = BriarBackend(ROOT, account)
    password = secrets.token_urlsafe(40)
    children = []
    try:
        status = await backend.start('MeshBriarTest', password, lan=False)
        assert status['protocol'] == 1
        assert status['tor'] != 'CONNECTED'
        assert set(status['channels']) == {'lan', 'bluetooth', 'internet'}
        assert status['channels']['bluetooth']['available'] is True
        assert status['channels']['bluetooth']['hardware'] in (
            'READY', 'NO_POWERED_ADAPTER', 'ADAPTER_UNAVAILABLE', 'CHECKING')
        for combination in itertools.product((False, True), repeat=3):
            policy = dict(zip(('lan', 'bluetooth', 'internet'), combination))
            result = await backend.request('POST', 'bridge/transports', policy)
            assert all(result['channels'][name]['allowed'] == value for name, value in policy.items())
            assert all(row['connectedContacts'] == 0 for row in result['channels'].values())
            assert result['tor'] != 'CONNECTED'
        await backend.request('POST', 'bridge/transports', dict(lan=False, bluetooth=False, internet=False))
        async with httpx.AsyncClient(trust_env=False) as client:
            rejected = await client.post(str(backend.client.base_url) + 'bridge/tor',
                headers={'Authorization': 'Bearer ' + backend._token},
                json=dict(epoch=100, enabled=True, transport='direct', bridges=[]))
            assert rejected.status_code == 400
        identity = status['authorId']
        connections = psutil.Process(backend.process.pid).net_connections(kind='tcp')
        api_port = backend.client.base_url.port
        listeners = [c for c in connections if c.status == 'LISTEN' and c.laddr.port == api_port]
        assert listeners and all(c.laddr.ip == '127.0.0.1' for c in listeners)
        async with httpx.AsyncClient(trust_env=False) as client:
            response = await client.get(str(backend.client.base_url) + 'bridge/status')
            assert response.status_code == 401
            response = await client.post(str(backend.client.base_url) + 'bridge/lan',
                headers={'Authorization': 'Bearer ' + backend._token}, content=b'x' * 128001)
            assert response.status_code == 413
        assert await backend.request('GET', 'contacts') == []
        link = await backend.request('GET', 'contacts/add/link')
        assert link['link'].startswith('briar://')
        assert not (account / 'auth_token').exists()
        children = [(p.pid, p.create_time()) for p in psutil.Process(backend.process.pid).children(recursive=True)]
        await backend.stop()
        status = await backend.start('MeshBriarTest', password, lan=False)
        assert status['authorId'] == identity
        await backend.stop()
        for _ in range(30):
            remaining = [pid for pid, created in children
                if psutil.pid_exists(pid) and psutil.Process(pid).create_time() == created]
            if not remaining:
                break
            await asyncio.sleep(.1)
        assert not remaining
        print(json.dumps(dict(native_core=True, loopback_only=True, authentication=True,
            request_bound=True, channel_policy_combinations=8, internet_revocation=True,
            restart_identity=True, child_cleanup=True)))
    finally:
        await backend.stop()


if __name__ == '__main__':
    asyncio.run(main())
