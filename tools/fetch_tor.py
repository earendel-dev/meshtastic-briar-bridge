"""Prepare the pinned Tor Expert Bundle without accepting mutable binaries.

The release manifest was generated from the Tor Project archive after detached
OpenPGP signature and signing-subkey binding verification. Every future build
checks both that archive hash and the hashes of the individual bundled files.
"""
import hashlib
import json
from pathlib import Path, PurePosixPath
import tarfile
import urllib.request


def ensure_bundle(root):
    """Download missing release assets and return verified source/data pairs."""
    root = Path(root).resolve()
    manifest = json.loads((root / 'data/tor_bundle.json').read_text(encoding='utf-8'))
    target = root / 'vendor/tor'
    assert target.resolve().is_relative_to(root)
    files = manifest['files']
    valid = all((target / name).is_file() and hashlib.sha256((target / name).read_bytes()).hexdigest() == digest
                for name, digest in files.items())
    if not valid:
        cache = root / 'build/cache'
        cache.mkdir(parents=True, exist_ok=True)
        archive = cache / ('tor-' + manifest['version'] + '.tar.gz')
        # A developer may already have verified this exact upstream archive.
        local = root / 'work/tor-reference' / manifest['archive'].rsplit('/', 1)[1]
        if local.is_file() and hashlib.sha256(local.read_bytes()).hexdigest() == manifest['sha256']:
            archive.write_bytes(local.read_bytes())
        if not archive.is_file() or hashlib.sha256(archive.read_bytes()).hexdigest() != manifest['sha256']:
            with urllib.request.urlopen(manifest['archive'], timeout=120) as response:
                payload = response.read(64 * 1024 * 1024 + 1)
            if len(payload) > 64 * 1024 * 1024 or hashlib.sha256(payload).hexdigest() != manifest['sha256']:
                raise ValueError('Tor archive does not match the reviewed release')
            archive.write_bytes(payload)
        with tarfile.open(archive, 'r:gz') as bundle:
            for name, digest in files.items():
                if PurePosixPath(name).is_absolute() or '..' in PurePosixPath(name).parts:
                    raise ValueError('Invalid Tor manifest path')
                destination = target / name
                if not destination.resolve().is_relative_to(target.resolve()):
                    raise ValueError('Tor destination escapes its asset directory')
                member = bundle.getmember(name)
                if not member.isfile() or member.size > 48 * 1024 * 1024:
                    raise ValueError('Invalid Tor archive member')
                payload = bundle.extractfile(member).read()
                if hashlib.sha256(payload).hexdigest() != digest:
                    raise ValueError('Tor component hash mismatch')
                destination.parent.mkdir(parents=True, exist_ok=True)
                destination.write_bytes(payload)
    return [(str(target / name), str(Path('tor') / Path(name).parent)) for name in files]


if __name__ == '__main__':
    ensure_bundle(Path(__file__).resolve().parents[1])
