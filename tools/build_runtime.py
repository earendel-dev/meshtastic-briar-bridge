"""Produce a portable OpenJDK runtime from the hash-pinned Temurin build tool."""
from pathlib import Path
import subprocess

from fetch_build_tools import ROOT, java_home


def main():
    """Link supported Java modules while retaining the JDK's generated legal notices."""
    jdk = java_home()
    target = ROOT / 'vendor/runtime'
    if not target.exists():
        subprocess.run([str(jdk / 'bin/jlink.exe'), '--module-path', str(jdk / 'jmods'),
            '--add-modules', 'java.se,jdk.crypto.ec,jdk.unsupported,jdk.charsets,jdk.naming.dns,jdk.zipfs',
            '--strip-debug', '--no-header-files', '--no-man-pages', '--compress=2',
            '--output', str(target)], check=True)
    subprocess.run([str(target / 'bin/java.exe'), '--version'], check=True)
    if not (target / 'legal/java.base/LICENSE').is_file():
        raise ValueError('Linked runtime is missing its legal notices')


if __name__ == '__main__':
    main()
