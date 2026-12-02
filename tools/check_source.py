"""Check source completeness without needing cached native binaries or private maintainer notes."""
import ast
import io
from pathlib import Path
import re
import tokenize

ROOT = Path(__file__).resolve().parents[1]
EXCLUDED = {'work', 'var', 'vendor', 'build', 'dist', '.git', '.venv', '__pycache__'}


def main():
    """Validate every owned Python module's syntax, documentation and credential exclusion."""
    checked = 0
    for file in ROOT.rglob('*.py'):
        if any(part in EXCLUDED for part in file.relative_to(ROOT).parts):
            continue
        source = file.read_text(encoding='utf-8-sig')
        tree = ast.parse(source, filename=str(file.relative_to(ROOT)))
        if not ast.get_docstring(tree):
            raise ValueError(f'Missing module documentation: {file.name}')
        for node in ast.walk(tree):
            if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)) and not ast.get_docstring(node):
                raise ValueError(f'Missing function contract: {file.name}:{node.lineno}')
        for token in tokenize.generate_tokens(io.StringIO(source).readline):
            if token.type == tokenize.COMMENT and re.search('[\u0400-\u04ff]', token.string):
                raise ValueError(f'Non-English source comment: {file.name}:{token.start[0]}')
        if re.search(r'(?:ghp_|github_pat_)[A-Za-z0-9_]{20,}', source):
            raise ValueError('Credential-like source text')
        checked += 1
    print('Documented Python modules checked:', checked)


if __name__ == '__main__':
    main()
