"""Prepare verified public resources for testing a staged JAR without replacing a running client."""
import json
from pathlib import Path
import shutil
import tempfile

ROOT = Path(__file__).resolve().parents[1]


def main():
    """Copy only public binaries/manifests into a fresh fixture; never copy a user account."""
    stage = ROOT / 'work/staged-backend'
    if not (stage / 'backend.jar').is_file():
        raise ValueError('Build the staged backend first')
    destination = Path(tempfile.mkdtemp(prefix='staged-assets-', dir=ROOT / 'work'))
    for name in ('runtime', 'tor'):
        shutil.copytree(ROOT / 'vendor' / name, destination / 'vendor' / name)
    (destination / 'vendor/briar').mkdir()
    shutil.copyfile(stage / 'backend.jar', destination / 'vendor/briar/backend.jar')
    shutil.copytree(ROOT / 'data', destination / 'data')
    manifest = json.loads((destination / 'data/backend_bundle.json').read_text())
    result = json.loads((stage / 'backend-build-result.json').read_text())
    manifest['provenance'] = result
    manifest['files']['vendor/briar/backend.jar'] = result['jar_sha256']
    (destination / 'data/backend_bundle.json').write_text(json.dumps(manifest, indent=2))
    (ROOT / 'work/staged-acceptance-path.txt').write_text(str(destination))
    print(destination)


if __name__ == '__main__':
    main()
