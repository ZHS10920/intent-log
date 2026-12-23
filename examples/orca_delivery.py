"""012. A disposable order project, one private branch per scripted attempt."""
from dataclasses import dataclass
import json
from pathlib import Path
import re

from domains.d2_api import APIRepairDomain
from examples.orca_compare import OWNERS, read_blob
from examples.orca_orders import TREES, git

ROOT = Path(__file__).resolve().parents[1] / 'artifacts' / 'orca-012'
CONTRACT = 'api_contract.json'


class DeliveryError(Exception):
    pass


def commit(path, files, message):
    for name, value in files.items():
        target = path/name
        if target.is_symlink():
            raise DeliveryError('unsafe_path')
        target.write_bytes(value if isinstance(value, bytes) else value.encode())
    git(path, 'add', '--', *files)
    git(path, 'commit', '-qm', message)


def prepare(root):
    root.mkdir(parents=True, mode=0o700)
    repo = root/TREES['A']
    repo.mkdir()
    git(repo, 'init', '-q', '-b', 'orders-seed')
    contract = APIRepairDomain(None, None).initial()
    commit(repo, {CONTRACT:json.dumps(contract, sort_keys=True)}, 'Initial contract')
    (root/'seed').write_bytes(git(repo, 'rev-parse', 'HEAD'))
    for owner in ('B','C'):
        git(repo, 'worktree', 'add', '-qb', 'seed-'+owner, str(root/TREES[owner]))


def verify(path, common):
    if (not path.is_dir() or path.resolve() != path or common.resolve() != common
            or git(path, 'rev-parse', '--show-toplevel').decode().strip() != str(path)
            or git(path, 'rev-parse', '--path-format=absolute', '--git-common-dir').decode().strip() != str(common)):
        raise DeliveryError('wrong_workspace')


@dataclass
class Attempt:
    path: Path
    common: Path
    owner: str
    name: str
    base: str
    observed: str = ''
    delivered: str = ''

    @property
    def marker(self):
        return 'Intent-Delivery: ' + self.name

    @property
    def allowed(self):
        return sorted(name for name, owner in OWNERS.items() if owner == self.owner)

    def head(self):
        verify(self.path, self.common)
        if git(self.path, 'symbolic-ref', '-q', 'HEAD').decode().strip() != 'refs/heads/'+self.name:
            raise DeliveryError('wrong_branch')
        return git(self.path, 'rev-parse', 'HEAD').decode().strip()

    def collect(self):
        """Poll the bound ref, not the working directory. Check every intermediate commit."""
        head = self.head()
        if self.delivered and head != self.delivered:
            raise DeliveryError('delivery_conflict')
        if head == self.observed and not self.delivered:
            return None
        parent = self.observed or self.base
        marked = bool(self.delivered)
        for line in git(self.path, 'rev-list', '--reverse', '--parents', parent+'..'+head).splitlines():
            sha, *parents = line.decode().split()
            if parents != [parent]:
                raise DeliveryError('nonlinear_history')
            changes = git(self.path, 'diff-tree', '--no-renames', '-r', '-z', '--name-only', parent, sha)
            if set(changes.decode().strip('\0').split('\0')) - {'', *self.allowed}:
                raise DeliveryError('outside_scope')
            message = git(self.path, 'show', '-s', '--format=%B', sha).decode()
            tags = [s for s in message.splitlines() if s.startswith('Intent-Delivery:')]
            if tags:
                if sha != head or tags != [self.marker] or message.rstrip().splitlines()[-1] != self.marker:
                    raise DeliveryError('delivery_conflict')
                marked = True
            parent = sha
        if parent != head:
            raise DeliveryError('rewritten_history')
        if marked:
            files = {name:read_blob(self.path,head,name) for name in self.allowed}
            self.observed = self.delivered = head
            return head, files
        self.observed = head
        return None


def assign(root, run):
    if not re.fullmatch('[a-zA-Z0-9-]{1,64}', run):
        raise DeliveryError('invalid_run')
    common = root/TREES['A']/'.git'
    seed = (root/'seed').read_text().strip()
    if not re.fullmatch('[a-f0-9]{40,64}', seed):
        raise DeliveryError('invalid_seed')
    tasks = {}
    for owner, name in TREES.items():
        path = root/name
        verify(path, common)
        if git(path, 'status', '--porcelain', '--ignored'):
            raise DeliveryError('dirty_sample')
        tasks[owner] = Attempt(path, common, owner, 'orders-'+run+'-'+owner, seed)
    if git(tasks['A'].path, 'ls-tree', '-r', '--name-only', seed).decode().splitlines() != [CONTRACT]:
        raise DeliveryError('invalid_seed')
    for task in tasks.values():
        git(task.path, 'switch', '-qc', task.name, seed)
    return tasks


def repair_tree(root, tasks, files):
    source = tasks['A']
    name = tasks['B'].name+'-repair'
    path = root/name
    git(source.path, 'worktree', 'add', '-qb', name, str(path), source.delivered)
    commit(path, files, 'Freeze original client for repair')
    return Attempt(path, source.common, 'B', name, git(path, 'rev-parse', 'HEAD').decode().strip())


if __name__ == '__main__':
    prepare(ROOT)
    print(ROOT/TREES['A'])
