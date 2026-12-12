"""Keep bundled Java at a verified stable path for Windows firewall application rules."""
from __future__ import annotations

import hashlib
import json
import os
from pathlib import Path
import shutil
import tempfile

from secure_config import _private_acl


def runtime_directory(root: Path, manifest: dict, cache: Path | None = None) -> Path:
    """Stage public Java files atomically and reject changes before executing the cache."""
    prefix = 'vendor/runtime/'
    expected = {name[len(prefix):]: digest for name, digest in manifest['files'].items()
                if name.startswith(prefix)}
    if 'bin/java.exe' not in expected:
        raise ValueError('Missing Java runtime')
    for name in expected:
        relative = Path(name)
        if relative.is_absolute() or '..' in relative.parts or ':' in name:
            raise ValueError('Invalid runtime resource path')
    version = hashlib.sha256(json.dumps(expected, sort_keys=True).encode()).hexdigest()[:24]
    parent = cache or Path(os.environ['LOCALAPPDATA']) / 'MeshBriarBridge' / 'runtime'
    parent.mkdir(parents=True, exist_ok=True)
    if parent.is_symlink():
        raise ValueError('Linked runtime cache')
    if os.name == 'nt':
        _private_acl(parent, directory=True)
    destination = parent / version
    if not destination.exists():
        temporary = Path(tempfile.mkdtemp(prefix='.install-', dir=parent))
        try:
            for name, digest in expected.items():
                source = root / prefix / name
                if source.is_symlink() or hashlib.sha256(source.read_bytes()).hexdigest() != digest:
                    raise ValueError('Runtime source integrity failed')
                target = temporary / name
                target.parent.mkdir(parents=True, exist_ok=True)
                shutil.copyfile(source, target)
            try:
                temporary.rename(destination)
            except FileExistsError:
                pass
        finally:
            if temporary.exists():
                shutil.rmtree(temporary)
    if destination.is_symlink():
        raise ValueError('Linked runtime version')
    actual = set()
    for path in destination.rglob('*'):
        if path.is_symlink():
            raise ValueError('Linked runtime file')
        if path.is_file():
            name = path.relative_to(destination).as_posix()
            actual.add(name)
            if expected.get(name) != hashlib.sha256(path.read_bytes()).hexdigest():
                raise ValueError('Runtime cache integrity failed')
    if actual != set(expected):
        raise ValueError('Incomplete runtime cache')
    return destination
