"""011: create an isolated, disposable three-worktree order sample."""
import json
import os
from pathlib import Path
import subprocess

from domains.d2_api import APIRepairDomain
from examples.api_migration import FORMATTER, consumer_files

ROOT = Path(__file__).resolve().parents[1] / 'artifacts' / 'orca-011'
TREES = {'A': 'Orders', 'B': 'Client', 'C': 'Format'}


def git(folder, *args):
    env = dict(PATH=os.defpath, GIT_CONFIG_NOSYSTEM='1', GIT_CONFIG_GLOBAL='/dev/null',
               GIT_NO_LAZY_FETCH='1', GIT_NO_REPLACE_OBJECTS='1', GIT_OPTIONAL_LOCKS='0',
               GIT_TERMINAL_PROMPT='0', GIT_ALLOW_PROTOCOL='')
    return subprocess.run(['/usr/bin/git', '-c', 'core.hooksPath=/dev/null',
                           '-c', 'user.name=Orders demo', '-c', 'user.email=demo@example.invalid',
                           *args], env=env, cwd=folder, capture_output=True, timeout=4,
                          check=True).stdout


def create(root):
    a, b, c = (root / name for name in TREES.values())
    domain = APIRepairDomain(None, None)

    def commit(folder, message, files):
        for name, data in files.items():
            text = data if isinstance(data, str) else json.dumps(data, sort_keys=True)
            (folder / name).write_text(text, encoding='utf-8')
        git(folder, 'add', '--', *files)
        git(folder, 'commit', '-qm', message)

    a.mkdir()
    git(a, 'init', '-q', '-b', 'api')
    old, new = domain.initial(), domain.expected('H')
    commit(a, 'Order contract v1', {'api_contract.json': old})
    git(a, 'worktree', 'add', '-qb', 'client', str(b))
    git(a, 'worktree', 'add', '-qb', 'format', str(c))
    commit(a, 'Order contract v2', {'api_contract.json': new})
    commit(b, 'Client v1', consumer_files(old))
    commit(b, 'Client v2', consumer_files(new))
    commit(c, 'Missing small amounts', {'formatting.py': FORMATTER.replace(
        'in records)', "in records if r['amount_cents'] != 7)")})
    commit(c, 'Format every order', {'formatting.py': FORMATTER})


if __name__ == '__main__':
    ROOT.mkdir(mode=0o700, parents=True, exist_ok=False)
    create(ROOT)
    print(ROOT / TREES['A'])
