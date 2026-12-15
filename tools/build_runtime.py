"""Produce a portable OpenJDK runtime from the hash-pinned Temurin build tool."""
import json
from pathlib import Path
import subprocess
from tempfile import mkdtemp
import time

from fetch_build_tools import ROOT, java_home


def expected_version():
    """Read the exact release version of the pinned Windows Java build."""
    return json.loads((ROOT / 'data/runtime_manifest.json').read_text(encoding='utf-8'))['java']['version']


def verify_runtime(target: Path, expected: str):
    """Require the patched Java executable and its upstream legal notices."""
    if target.is_symlink() or target.is_junction() or target.resolve() != target:
        raise ValueError('Invalid Java runtime directory')
    release = (target / 'release').read_text(encoding='ascii').splitlines()
    if f'JAVA_VERSION="{expected.split("+", 1)[0]}"' not in release:
        raise ValueError('Linked Java runtime does not match the pinned version')
    if not (target / 'legal/java.base/LICENSE').is_file():
        raise ValueError('Linked runtime is missing its legal notices')
    java = target / 'bin/java.exe'
    if java.is_symlink() or not java.resolve().is_relative_to(target.resolve()):
        raise ValueError('Invalid linked Java executable')
    result = subprocess.run([str(java), '--version'], check=True, capture_output=True, text=True, timeout=20)
    if f'(build {expected})' not in result.stdout:
        raise ValueError('Java executable does not match the pinned release build')


def move_runtime(source: Path, destination: Path):
    """Allow Windows to release its handle to a just-executed Java image."""
    for attempt in range(6):
        try:
            source.rename(destination)
            return
        except PermissionError:
            if attempt == 5 or destination.exists():
                raise
            time.sleep(0.5)


def main():
    """Link supported Java modules while retaining the JDK's generated legal notices."""
    target = ROOT / 'vendor/runtime'
    if target.is_symlink() or target.is_junction() or target.resolve() != target:
        raise ValueError('Invalid Java runtime directory')
    expected = expected_version()
    if target.exists():
        try:
            verify_runtime(target, expected)
        except (FileNotFoundError, ValueError, subprocess.SubprocessError):
            pass
        else:
            print('Verified linked Java runtime:', expected)
            return
    jdk = java_home()
    work = ROOT / 'work'
    work.mkdir(exist_ok=True)
    if work.resolve() != work:
        raise ValueError('Invalid Java staging directory')
    stage = Path(mkdtemp(prefix='java-runtime-', dir=work))
    if not stage.resolve().is_relative_to(work):
        raise ValueError('Java staging escaped the build workspace')
    candidate = stage / 'candidate'
    subprocess.run([str(jdk / 'bin/jlink.exe'), '--module-path', str(jdk / 'jmods'),
        '--add-modules', 'java.se,jdk.crypto.ec,jdk.unsupported,jdk.charsets,jdk.naming.dns,jdk.zipfs',
        '--strip-debug', '--no-header-files', '--no-man-pages', '--compress=2',
        '--output', str(candidate)], check=True)
    # Check the fully linked runtime before moving either directory into place.
    verify_runtime(candidate, expected)
    previous = stage / 'previous'
    if target.exists():
        move_runtime(target, previous)
    try:
        move_runtime(candidate, target)
    except OSError:
        if previous.exists() and not target.exists():
            move_runtime(previous, target)
        raise
    print('Verified linked Java runtime:', expected)


if __name__ == '__main__':
    main()
