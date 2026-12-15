"""Normalized source fingerprint shared by the builder and release packager."""
import hashlib
from pathlib import Path
import subprocess


TEXT_SUFFIXES = frozenset(('.py', '.pyi', '.md', '.txt', '.json', '.toml', '.ini', '.cfg',
    '.yaml', '.yml', '.xml', '.ps1', '.bat', '.cmd', '.spec', '.gradle', '.java', '.kt',
    '.kts', '.properties', '.asc', '.csv', '.html', '.qss', '.svg'))


def source_bytes(path):
    """Normalize source text only; fonts and other binary inputs must stay byte-identical."""
    path = Path(path)
    data = path.read_bytes()
    is_text = path.suffix.lower() in TEXT_SUFFIXES or path.name in ('LICENSE', 'NOTICE',
        '.gitignore', '.gitattributes', '.gitmodules', '.editorconfig')
    return data.replace(b'\r\n', b'\n') if is_text else data


def source_paths(root):
    """List Git-indexed release paths without discovering private working-tree files."""
    names = subprocess.check_output(['git', 'ls-files', '--cached', '-z'], cwd=root)
    return sorted(set(filter(None, names.decode('utf-8').split('\0'))))


def source_digest(root):
    """Hash tracked working-tree contents, excluding the generated fingerprint."""
    root = Path(root)
    digest = hashlib.sha256()
    for name in source_paths(root):
        if name == 'build_info.py':
            continue
        path = root / name
        if path.is_file():
            data = source_bytes(path)
            digest.update(name.encode('utf-8') + b'\0')
            digest.update(hashlib.sha256(data).digest())
    return digest.hexdigest()
