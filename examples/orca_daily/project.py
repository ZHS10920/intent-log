"""Read-only Git admission. No commands, paths or test programs from the panel."""

import copy
import hashlib
import json
import re
import subprocess
from pathlib import Path


class Rejected(Exception):
    """Only constant reason codes may cross the control boundary."""


def require(ok, reason):
    if not ok:
        raise Rejected(reason)


def sha(data):
    return hashlib.sha256(data).hexdigest()


def digest(value):
    return sha(json.dumps(value, sort_keys=True).encode())


def git(path, *args, stdin=None):
    try:
        return subprocess.run(
            [
                '/usr/bin/git',
                '-c',
                'core.hooksPath=/dev/null',
                '-c',
                'core.fsmonitor=false',
                '-c',
                'core.untrackedCache=false',
                *args,
            ],
            cwd=path,
            input=stdin,
            env=dict(
                PATH='/usr/bin:/bin',
                GIT_CONFIG_GLOBAL='/dev/null',
                GIT_CONFIG_NOSYSTEM='1',
                GIT_NO_LAZY_FETCH='1',
                GIT_NO_REPLACE_OBJECTS='1',
                GIT_OPTIONAL_LOCKS='0',
                GIT_ALLOW_PROTOCOL='',
                GIT_TERMINAL_PROMPT='0',
            ),
            timeout=5,
            check=True,
            capture_output=True,
        ).stdout
    except (OSError, subprocess.SubprocessError):
        raise Rejected('git_unavailable') from None


def line(path, *args):
    return git(path, *args).decode().strip()


def common(path):
    return line(path, 'rev-parse', '--path-format=absolute', '--git-common-dir')


def profile(project, path, base=None):
    from .suite import PATHS, suite_hash

    return dict(
        project=project,
        common=common(path),
        base=base or line(path, 'rev-parse', 'HEAD'),
        paths=copy.deepcopy(PATHS),
        suite='projection-v1',
        suite_hash=suite_hash(),
        expose='project_intents.signature',
        fingerprint='log.py.sha256',
        routes={'caller.C1': 'B'},
        depends={'B': 'A'},
    )


def identity(row, plan):
    path = Path(row['path'])
    require(
        path.is_absolute()
        and path.resolve() == path
        and line(path, 'rev-parse', '--show-toplevel') == str(path)
        and common(path) == plan['common'],
        'wrong_repository',
    )
    require(line(path, 'symbolic-ref', '--short', 'HEAD') == row['branch'], 'wrong_branch')
    return line(path, 'rev-parse', 'HEAD')


def history(path, start, head, allowed):
    if start == head:
        return
    parent = start
    for entry in git(path, 'rev-list', '--parents', '--reverse', start + '..' + head).splitlines():
        commit, *parents = entry.decode().split()
        require(parents == [parent], 'nonlinear_history')
        diff = git(path, 'diff-tree', '--no-renames', '-r', '--raw', '-z', parent, commit).split(b'\0')
        for meta, name in zip(diff[::2], diff[1::2]):
            old, new, _, _, kind = meta.split()
            require(
                kind == b'M'
                and old[1:] == new
                and new in (b'100644', b'100755')
                and name.decode() in allowed,
                'outside_scope',
            )
        parent = commit
    require(parent == head, 'rewritten_history')


def verify(plan, role, expected=None, *, after=None):
    row = plan['roles'][role]
    path = Path(row['path'])
    head = identity(row, plan)
    require(not expected or head == expected, 'head_changed')
    # Even a read-only git status can invoke configured clean filters.
    keys = git(path, 'config', '--name-only', '--list').lower().splitlines()
    require(not any(k.startswith(b'filter.') for k in keys), 'external_filter')
    require(
        not git(path, 'status', '--porcelain=v1', '--untracked-files=all', '--ignore-submodules=none'),
        'dirty_workspace',
    )
    if after:
        require(head != after, 'unchanged_repair')
    history(path, after or row['initial'], head, plan['paths'][role])
    require(line(path, 'rev-parse', 'HEAD') == head, 'head_changed')
    return head


def read_files(path, commit, names):
    entries = git(path, 'ls-tree', '-r', '-z', commit, '--', *names)
    files = {}
    for entry in entries.split(b'\0'):
        if not entry:
            continue
        meta, name = entry.split(b'\t', 1)
        mode, kind, oid = meta.decode().split()
        require(mode in ('100644', '100755') and kind == 'blob' and name.decode() in names, 'file_type')
        require(int(line(path, 'cat-file', '-s', oid)) <= 131072, 'file_size')
        files[name.decode()] = git(path, 'cat-file', 'blob', oid).decode()
    require(set(files) == set(names), 'missing_file')
    return files


def bind(config, host, pick):
    require(
        host.get('truncated') is False
        and set(pick) in ({'A', 'B'}, {'A', 'B', 'C'})
        and len(set(pick.values())) == len(pick),
        'ambiguous_binding',
    )
    require(re.fullmatch('[0-9a-f]{40}|[0-9a-f]{64}', config['base']), 'invalid_base')
    plan = dict(config, roles={})
    rows = host['workspaces']
    for role in sorted(pick):
        found = [r for r in rows if r['id'] == pick[role]]
        require(len(found) == 1, 'ambiguous_binding')
        w = found[0]
        require(
            w['projectId'] == config['project']
            and w['hostId'] == 'local'
            and w['kind'] == 'worktree'
            and w['branch']
            and w['id']
            and sum(r['path'] == w['path'] for r in rows) == 1,
            'wrong_workspace',
        )
        row = plan['roles'][role] = {k: w[k] for k in ('id', 'path', 'branch')}
        # Orca CLI can return a full local ref. Keep the plan in short-name form
        # and verify it against the actual symbolic HEAD before admission.
        row['branch'] = row['branch'].removeprefix('refs/heads/')
        if role == 'A':
            from .existing import SUITE, config as existing_config
            if config.get('suite') == SUITE:
                require(set(pick) == {'A','B','C'} and
                        config == existing_config(config['project'], w['path']), 'untrusted_profile')
            else:
                require(config == profile(config['project'], w['path'], config['base']), 'untrusted_profile')
        row['initial'] = config['base']
        row['initial'] = verify(plan, role)
        if config.get('suite') == 'existing-unittest-v1':
            require(row['initial'] == config['base'], 'new_round_required')
        read_files(w['path'], config['base'], config['paths'][role])
    require(len({r['branch'] for r in plan['roles'].values()}) == len(pick), 'duplicate_branch')
    return plan
