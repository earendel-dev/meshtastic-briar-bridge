"""Package reviewed application source and the pinned corresponding Briar Core source."""
import ast
import hashlib
import json
from pathlib import Path
import re
import subprocess
import sys
import zipfile

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from app_version import APP_NAME, VERSION


def main():
    """Create source and checksum assets without including accounts, caches or private notes."""
    from check_language import check_sources, check_history
    language_failures = check_sources(ROOT) + check_history(ROOT)
    if language_failures:
        raise RuntimeError('English release gate failed: ' + '; '.join(language_failures))
    import build_info
    from source_manifest import source_digest, source_paths
    if source_digest(ROOT) != build_info.SOURCE_DIGEST:
        raise RuntimeError('Source changed after the executable build. Rebuild before packaging.')
    destination = ROOT / 'var/dist'
    binary = destination / (APP_NAME + '.exe')
    if not binary.is_file():
        raise ValueError('Build the executable first')
    provenance = json.loads((ROOT / 'data/backend_bundle.json').read_text())['provenance']
    upstream = provenance['upstream_commit']
    if not re.fullmatch('[0-9a-f]{40}', upstream):
        raise ValueError('Invalid upstream revision')
    core_archive = ROOT / 'work' / f'briar-core-{upstream}.zip'
    subprocess.run(['git', '-C', str(ROOT / 'work/briar-core-mirror'), 'archive',
                    '--format=zip', '--output=' + str(core_archive), upstream], check=True)
    archive = destination / f'{APP_NAME}-{VERSION}-source.zip'
    with zipfile.ZipFile(archive, 'w', compression=zipfile.ZIP_DEFLATED) as output:
        for name in source_paths(ROOT):
            file = ROOT / name
            if not file.is_file():
                continue
            if file.is_symlink() or not file.resolve().is_relative_to(ROOT):
                raise ValueError('Linked source file')
            data = file.read_bytes()
            if file.suffix == '.py':
                ast.parse(data, filename=name)
            if re.search(rb'(?:ghp_|github_pat_)[A-Za-z0-9_]{20,}', data):
                raise ValueError('Credential-like source text')
            output.writestr(name, data)
        output.write(core_archive, 'upstream/' + core_archive.name)
    checksums = []
    for file in (binary, archive):
        with file.open('rb') as stream:
            checksums.append(hashlib.file_digest(stream, 'sha256').hexdigest() + '  ' + file.name)
    (destination / 'SHA256SUMS.txt').write_text('\n'.join(checksums) + '\n', encoding='ascii')
    print('Packaged executable, corresponding source and SHA256SUMS.txt')


if __name__ == '__main__':
    main()
