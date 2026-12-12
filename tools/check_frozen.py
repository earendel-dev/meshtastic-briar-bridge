"""Run a windowed executable's isolated self-check with bounded process-tree ownership."""
import argparse
import asyncio
import json
from pathlib import Path
import sys

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from windows_job import ProcessJob


async def check(executable, output):
    """Require a successful real packaged check and terminate a stuck diagnostic child tree."""
    output.unlink(missing_ok=True)
    from PyInstaller.archive.readers import CArchiveReader
    archive = CArchiveReader(str(executable.resolve()))
    for name in archive.toc:
        normalized = name.replace('\\', '/').lower()
        if '/' not in normalized and (normalized == 'ucrtbase.dll' or normalized.startswith('api-ms-win-crt-')):
            raise RuntimeError('A private UCRT library escaped into the Qt/Python runtime scope')
        if '/' not in normalized and (normalized == 'icuuc.dll' or normalized.startswith('icudt')):
            raise RuntimeError('An external ICU library shadowed the Windows ICU API')
    process = await asyncio.create_subprocess_exec(str(executable.resolve()), '--self-check', str(output.resolve()),
        cwd=ROOT, stdout=asyncio.subprocess.DEVNULL, stderr=asyncio.subprocess.DEVNULL)
    job = ProcessJob(process)
    try:
        await asyncio.wait_for(process.wait(), 180)
        if process.returncode != 0 or not output.is_file():
            raise RuntimeError('Packaged self-check failed before producing its result')
        result = json.loads(output.read_text())
        if not result.get('success'):
            raise RuntimeError('Packaged self-check did not pass')
        from source_manifest import source_digest
        if result.get('source_digest') != source_digest(ROOT):
            raise RuntimeError('Packaged executable does not match current source')
        print(json.dumps(result))
    finally:
        job.close()
        if process.returncode is None:
            process.kill()
        await process.wait()


def main():
    """Accept an explicit local build path and an anonymous diagnostic output path."""
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('executable', type=Path)
    parser.add_argument('--output', type=Path, default=ROOT / 'work/frozen-check.json')
    args = parser.parse_args()
    asyncio.run(check(args.executable, args.output))


if __name__ == '__main__':
    main()
