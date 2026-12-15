"""Prepare hash-pinned public build tools without using the user's Java install."""
from __future__ import annotations

import hashlib
import json
from pathlib import Path, PurePosixPath
import stat
import subprocess
import urllib.request
import zipfile

ROOT = Path(__file__).resolve().parents[1]


def digest(path: Path) -> str:
    """Hash a file incrementally so large build inputs do not occupy RAM."""
    with path.open('rb') as stream:
        return hashlib.file_digest(stream, 'sha256').hexdigest()


def download(metadata: dict) -> Path:
    """Retrieve one exact upstream release asset and enforce its pinned digest."""
    cache = ROOT / 'work/downloads'
    cache.mkdir(parents=True, exist_ok=True)
    path = cache / metadata['archive']
    if path.exists() and digest(path) == metadata['sha256']:
        return path
    if metadata['repository'] == 'gradle/gradle-distributions':
        temporary = path.with_suffix(path.suffix + '.partial')
        request = urllib.request.Request(metadata['url'], headers={'User-Agent': 'MeshBriarBridge-build'})
        with urllib.request.urlopen(request, timeout=30) as response, temporary.open('wb') as output:
            total = 0
            while chunk := response.read(1024 * 1024):
                total += len(chunk)
                if total > 512 * 1024 * 1024:
                    raise ValueError('Build-tool download exceeds its bound')
                output.write(chunk)
        if digest(temporary) != metadata['sha256']:
            raise ValueError('Build-tool archive does not match the reviewed release')
        temporary.replace(path)
    else:
        subprocess.run(['gh', 'release', 'download', metadata['tag'], '--repo', metadata['repository'],
                        '--pattern', metadata['archive'], '--dir', str(cache), '--clobber'],
                       check=True, timeout=1800)
    if digest(path) != metadata['sha256']:
        raise ValueError('Build-tool archive does not match the reviewed release')
    return path


def java_home() -> Path:
    """Extract the pinned OpenJDK into a checked project-owned vendor directory."""
    metadata = json.loads((ROOT / 'data/runtime_manifest.json').read_text())['java']
    archive = download(metadata)
    target = ROOT / 'vendor/jdk'
    if target.is_symlink() or target.is_junction() or not target.resolve().is_relative_to(ROOT):
        raise ValueError('Invalid Java build-tool directory')
    with zipfile.ZipFile(archive) as source:
        version_files = ('release', 'bin/java.exe', 'bin/jlink.exe', 'jmods/java.base.jmod')
        if all((target / filename).is_file() and digest(target / filename)
               == hashlib.sha256(source.read(metadata['root'] + '/' + filename)).hexdigest()
               for filename in version_files):
            return target
        for entry in source.infolist():
            name = PurePosixPath(entry.filename)
            if (name.is_absolute() or '..' in name.parts or not name.parts
                    or name.parts[0] != metadata['root'] or stat.S_ISLNK(entry.external_attr >> 16)):
                raise ValueError('Unexpected Java archive resource')
            relative = Path(*name.parts[1:])
            destination = target / relative
            if not destination.resolve().is_relative_to(target.resolve()):
                raise ValueError('Java extraction escaped its vendor directory')
            if entry.is_dir():
                destination.mkdir(parents=True, exist_ok=True)
            else:
                destination.parent.mkdir(parents=True, exist_ok=True)
                with source.open(entry) as incoming, destination.open('wb') as output:
                    while chunk := incoming.read(1024 * 1024):
                        output.write(chunk)
    return target


def gradle_archive() -> Path:
    """Return the verified Gradle distribution for the upstream wrapper."""
    metadata = json.loads((ROOT / 'data/runtime_manifest.json').read_text())['gradle']
    return download(metadata)


if __name__ == '__main__':
    print('Java:', java_home())
    print('Gradle:', gradle_archive())
