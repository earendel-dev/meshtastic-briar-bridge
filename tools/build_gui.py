"""Build the windowed Windows executable from verified public runtime assets."""
import subprocess
import sys
import os
from pathlib import Path

from build_manifest import ROOT, generate
from fetch_tor import ensure_bundle


def main():
    """Validate build assets and produce a GUI executable with no bundled user profile."""
    if sys.version_info[:3] < (3, 14, 10):
        raise RuntimeError('Windows release builds require Python 3.14.10 or later.')
    ensure_bundle(ROOT)
    generate()
    from source_manifest import source_digest
    from datetime import datetime, timezone
    (ROOT / 'build_info.py').write_text(
        '\"\"\"Generated normalized source provenance for the packaged executable.\"\"\"\n'
        + 'SOURCE_DIGEST = ' + repr(source_digest(ROOT)) + '\n'
        + 'BUILT_UTC = ' + repr(datetime.now(timezone.utc).isoformat()) + '\n', encoding='utf-8')
    environment = os.environ.copy()
    system = Path(os.environ.get('SystemRoot', 'C:/Windows'))
    environment['PATH'] = os.pathsep.join(map(str, (Path(sys.executable).parent,
        Path(sys.base_prefix), Path(sys.base_prefix) / 'DLLs', system / 'System32', system)))
    subprocess.run([sys.executable, '-m', 'PyInstaller', '--noconfirm', '--clean',
        '--distpath', str(ROOT / 'var/dist'), '--workpath', str(ROOT / 'var/build'),
        str(ROOT / 'gui.spec')], cwd=ROOT, env=environment, check=True)


if __name__ == '__main__':
    main()
