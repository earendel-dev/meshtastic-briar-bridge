"""Record exact portable runtime and modified-core resources for distribution checks."""
import hashlib
import json
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]


def generate():
    """Hash public executable resources without reading any account or private profile data."""
    files = [ROOT / 'vendor/briar/backend.jar'] + sorted((ROOT / 'vendor/runtime').rglob('*'))
    result = {}
    for file in files:
        if file.is_file():
            if file.is_symlink() or not file.resolve().is_relative_to(ROOT / 'vendor'):
                raise ValueError('Linked runtime resource')
            with file.open('rb') as stream:
                result[file.relative_to(ROOT).as_posix()] = hashlib.file_digest(stream, 'sha256').hexdigest()
    if 'vendor/runtime/bin/java.exe' not in result or 'vendor/briar/backend.jar' not in result:
        raise ValueError('Incomplete backend runtime')
    provenance = json.loads((ROOT / 'work/backend-build-result.json').read_text())
    output = dict(protocol=1, provenance=provenance, files=result)
    (ROOT / 'data/backend_bundle.json').write_text(json.dumps(output, indent=2) + '\n', encoding='utf-8')
    return output


if __name__ == '__main__':
    generate()
