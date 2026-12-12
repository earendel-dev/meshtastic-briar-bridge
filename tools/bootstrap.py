"""Recreate every public native build input from a clean checkout on Windows."""
import argparse
from pathlib import Path
import subprocess
import sys

from build_manifest import generate
from fetch_build_tools import ROOT, gradle_archive, java_home
from fetch_tor import ensure_bundle


def main():
    """Prepare pinned tools, compile the actual Core/runtime, then optionally freeze the GUI."""
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--build-exe', action='store_true')
    args = parser.parse_args()
    java_home()
    gradle_archive()
    ensure_bundle(ROOT)
    for script in ('build_backend.py', 'build_runtime.py'):
        subprocess.run([sys.executable, '-X', 'utf8', str(ROOT / 'tools' / script)], cwd=ROOT, check=True)
    generate()
    if args.build_exe:
        subprocess.run([sys.executable, '-X', 'utf8', str(ROOT / 'tools/build_gui.py')], cwd=ROOT, check=True)


if __name__ == '__main__':
    main()
