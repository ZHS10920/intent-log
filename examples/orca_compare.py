"""Spec 011. Compare committed order artifacts without importing candidate code."""
import hashlib
import json
from pathlib import Path
import signal
import subprocess
import sys

from domains.d2_api import APIRepairDomain, CHECK_IDS, EVALUATOR
from examples.orca_orders import ROOT, TREES, git
from experiments.local_repair_sandbox import Sandbox, SandboxUnavailable

OWNERS = APIRepairDomain.plan['owners']
CHECKS = {name: ids for name, ids in CHECK_IDS.items() if OWNERS[name] != 'A'}
SUITE = hashlib.sha256((EVALUATOR + json.dumps(CHECKS, sort_keys=True) + 'final=True').encode()).hexdigest()


class Invalid(ValueError):
    pass


def inspect_sample(root):
    common = root / TREES['A'] / '.git'
    versions = {}
    for owner, name in TREES.items():
        folder = root / name
        if not folder.is_dir() or folder.resolve() != folder:
            raise Invalid('示例工作区缺失或路径已改变')
        def location(flag):
            return Path(git(folder, 'rev-parse', '--path-format=absolute', flag).decode().strip())
        if location('--show-toplevel') != folder or location('--git-common-dir') != common:
            raise Invalid('工作区不属于指定的订单仓库')
        versions[owner] = git(folder, 'rev-list', '--first-parent', '--max-count=2',
                              'HEAD').decode('ascii').splitlines()
        if len(versions[owner]) != 2:
            raise Invalid('示例提交不足，请检查工作区')
    return {'versions': versions, 'suite': SUITE}


def read_blob(folder, commit, name):
    entry = git(folder, 'ls-tree', commit, '--', name).split()
    if not entry or entry[0] not in (b'100644', b'100755') or entry[1] != b'blob':
        raise Invalid(name + ' 缺失或不是普通文件')
    oid = entry[2].decode('ascii')
    if int(git(folder, 'cat-file', '-s', oid)) > 16384:
        raise Invalid(name + ' 超过 16 KiB')
    return git(folder, 'cat-file', 'blob', oid)


def unique(pairs):
    result = dict(pairs)
    if len(result) != len(pairs):
        raise Invalid('JSON 键重复')
    return result


def evaluate(sandbox, contract, files):
    if not sandbox.verified:
        raise Invalid('沙箱尚未通过自检')
    runner = EVALUATOR.replace('CONTRACT_VALUE', repr(contract)).replace('FINAL_VALUE', 'True')
    response = sandbox.run(runner, files)
    if response['reason'] or response['returncode']:
        raise Invalid('检查进程超时、超限或异常退出')
    try:
        checks = json.loads(response['stdout'], object_pairs_hook=unique)
    except json.JSONDecodeError:
        raise Invalid('检查输出格式异常') from None
    if not isinstance(checks, dict) or checks.keys() != CHECKS.keys():
        raise Invalid('检查结果不完整')
    failed = []
    for name, ids in CHECKS.items():
        group = checks[name]
        if (not isinstance(group, dict) or set(group) != set(ids)
                or any(type(v) is not bool for v in group.values())):
            raise Invalid('检查项缺失或格式异常')
        failed.extend(key for key in ids if not group[key])
    return sorted(failed)


def compare(root, preview, commits):
    if inspect_sample(root) != preview:
        raise Invalid('提交已变化，请重新预览')
    if not isinstance(commits, dict) or set(commits) != {'old', 'new', 'B', 'C'}:
        raise Invalid('请选择四个提交')
    domain = APIRepairDomain(None, None)
    expected = {'old': domain.initial(), 'new': domain.expected('H')}
    hashes, files, contracts = {}, {}, {}
    for key, commit in commits.items():
        owner = 'A' if key in expected else key
        if commit not in preview['versions'][owner]:
            raise Invalid('提交不在预览中')
        for name, who in OWNERS.items():
            if who != owner:
                continue
            raw = read_blob(root / TREES[owner], commit, name)
            hashes[key + '/' + name] = hashlib.sha256(raw).hexdigest()
            content = raw.decode('utf-8')
            if key in expected:
                if json.loads(content, object_pairs_hook=unique) != expected[key]:
                    raise Invalid('仅支持基线 v1 与目标 v2 订单契约')
                contracts[key] = content
            else:
                files[name] = content

    sandbox = Sandbox()
    sandbox.selfcheck()
    failed = {key: evaluate(sandbox, expected[key], {**files, 'api_contract.json': value})
              for key, value in contracts.items()}
    old, new = set(failed['old']), set(failed['new'])
    return dict(failed, added=sorted(new-old), removed=sorted(old-new), persistent=sorted(old & new),
                owners={k: OWNERS[name] for name, ids in CHECKS.items() for k in ids},
                hashes=hashes, commits=commits, suite=SUITE)


def main():
    try:
        data = json.load(sys.stdin)
        if data['op'] == 'preview':
            result = inspect_sample(ROOT)
        elif data['op'] == 'compare':
            result = compare(ROOT, data['preview'], data['commits'])
        else:
            raise Invalid('请求无效')
    except Invalid as exc:
        result = {'error': str(exc)}
    except SandboxUnavailable:
        result = {'error': 'macOS 沙箱自检失败，未执行检查'}
    except (OSError, subprocess.SubprocessError, ValueError, KeyError, TypeError):
        result = {'error': '无法读取订单样本，请检查提交及文件格式'}
    print(json.dumps(result))


if __name__ == '__main__':
    def stop(*_):
        raise SystemExit(1)
    signal.signal(signal.SIGTERM, stop)
    main()
