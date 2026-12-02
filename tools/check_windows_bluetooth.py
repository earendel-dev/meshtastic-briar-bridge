"""Run Windows Winsock stream and physical-adapter SDP regressions without contacting a peer."""
from pathlib import Path
import os
import subprocess

from fetch_build_tools import ROOT, java_home


def main():
    """Compile the native harnesses against the exact built backend and run each with finite bounds."""
    if os.name != 'nt':
        raise RuntimeError('Windows Bluetooth acceptance requires Windows')
    jar = ROOT / 'vendor/briar/backend.jar'
    if not jar.is_file():
        raise RuntimeError('Build the native backend first')
    jdk = java_home()
    classes = ROOT / 'work/windows-bluetooth-check'
    classes.mkdir(parents=True, exist_ok=True)
    names = ('WindowsBluetoothStreamSmoke', 'WindowsBluetoothSmoke')
    sources = [ROOT / 'tools/native' / (name + '.java') for name in names]
    subprocess.run([str(jdk / 'bin/javac.exe'), '-cp', str(jar), '-d', str(classes),
                    *map(str, sources)], check=True, timeout=60)
    for name in names:
        subprocess.run([str(jdk / 'bin/java.exe'), '-cp', str(classes) + os.pathsep + str(jar),
                        'org.briarproject.bramble.plugin.bluetooth.' + name], check=True, timeout=30)


if __name__ == '__main__':
    main()
