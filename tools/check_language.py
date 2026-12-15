"""Reject Cyrillic outside explicit UI resources and in repository publication metadata."""
import argparse
import json
from pathlib import Path
import re
import subprocess

ROOT=Path(__file__).resolve().parents[1]
CYRILLIC=re.compile(r'[\u0400-\u04ff]')
RESOURCES=frozenset(('i18n_ru.py','i18n_client.py','i18n_names.py','i18n_aliases.py',
    'gui/locale_resources.py','bridge_readiness_text.py','contact_recovery_text.py',
    'bridge_dashboard_text.py','public_bridge_text.py','radio_chat_text.py'))
TEXT=frozenset(('.py','.pyi','.md','.txt','.json','.toml','.ini','.cfg','.yaml','.yml',
    '.xml','.ps1','.bat','.cmd','.spec','.gradle','.java','.kt','.kts','.properties','.csv','.html','.qss','.svg'))


def git(root,*args):
    """Read repository state without running a shell or changing any references."""
    return subprocess.check_output(['git',*args],cwd=root).decode('utf-8')


def check_sources(root):
    """Scan source/documentation/configuration paths, permitting only explicit localization resources."""
    failures=[]
    names=git(root,'ls-files','--cached','--others','--exclude-standard','-z').split('\0')
    for name in sorted(set(filter(None,names))):
        if CYRILLIC.search(name):
            failures.append('Cyrillic path: '+name)
        file=root/name
        if not file.is_file() or file.suffix.lower() not in TEXT or name in RESOURCES:
            continue
        try:
            source=file.read_text(encoding='utf-8-sig')
        except UnicodeError:
            failures.append('Non-UTF-8 source: '+name)
            continue
        for number,line in enumerate(source.splitlines(),1):
            if CYRILLIC.search(line):
                failures.append(f'Cyrillic outside UI resources: {name}:{number}')
    return failures


def check_history(root):
    """Check all available active references and reachable messages, including annotated tags."""
    failures=[]
    for record in git(root,'for-each-ref','--format=%(refname)\t%(contents:subject)').splitlines():
        if CYRILLIC.search(record):
            failures.append('Cyrillic Git reference or annotation: '+record.split('\t')[0])
    for record in git(root,'log','--all','--format=%H%x00%B%x00').split('\0'):
        if CYRILLIC.search(record):
            failures.append('Cyrillic Git history message')
    return failures


def check_metadata(repo,releases,branches,tags):
    """Check only project-owned publication fields, excluding personal account data."""
    failures=[]
    values=[('repository '+key,repo.get(key,'')) for key in ('name','description','homepage')]
    values += [('topic',value) for value in repo.get('topics',[])]
    values += [('branch',row['name']) for row in branches]
    values += [('tag',row['name']) for row in tags]
    for row in releases:
        values += [('release '+key,row.get(key,'')) for key in ('name','body','tag_name')]
        values += [('release asset',asset['name']) for asset in row.get('assets',[])]
    for name,value in values:
        if isinstance(value,str) and CYRILLIC.search(value):
            failures.append('Cyrillic GitHub '+name)
    return failures


def remote(root):
    """Use the existing GitHub credential environment without printing credentials or response bodies."""
    url=git(root,'remote','get-url','origin').strip()
    match=re.fullmatch(r'https://github\.com/([A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+?)(?:\.git)?',url)
    if not match:
        raise ValueError('A credential-free canonical GitHub origin is required')
    repository=match.group(1)

    def get(path,pages=False):
        """Decode authenticated API results without retaining unrelated personal metadata."""
        command=['gh','api','repos/'+repository+path]
        if pages:
            command+=['--paginate','--slurp']
        result=subprocess.run(command,cwd=root,check=True,capture_output=True,text=True,encoding='utf-8')
        data=json.loads(result.stdout)
        return [row for page in data for row in page] if pages else data

    return check_metadata(get(''),get('/releases?per_page=100',True),
        get('/branches?per_page=100',True),get('/tags?per_page=100',True))


def main():
    """Fail clearly on source, history or GitHub language drift before release preparation."""
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--root',type=Path,default=ROOT)
    parser.add_argument('--history',action='store_true')
    parser.add_argument('--remote',action='store_true')
    args=parser.parse_args()
    failures=check_sources(args.root)
    if args.history:
        failures+=check_history(args.root)
    if args.remote:
        failures+=remote(args.root)
    if failures:
        print('\n'.join(failures))
        raise SystemExit(1)
    print('English source, UI resource boundaries'+(', Git history' if args.history else '')
        +(', GitHub metadata' if args.remote else '')+': passed')


if __name__=='__main__':
    main()
