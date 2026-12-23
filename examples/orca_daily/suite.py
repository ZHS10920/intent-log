"""013 projection-v1. Only these baseline modules and role files enter the sandbox."""

import asyncio
import json
import threading
from pathlib import Path

from .isolation import TreeSandbox
from .project import read_files, require, sha

PATHS = {
    'A': ['intentlog/log.py', 'tests/test_log.py'],
    'B': ['intentlog/coordinator.py'],
    'C': ['tests/test_budget.py'],
}
INPUTS = [
    'intentlog/__init__.py',
    'intentlog/domain.py',
    'intentlog/budget.py',
    'domains/__init__.py',
    'domains/d4_sim/__init__.py',
    'domains/d1_text/__init__.py',
    'domains/d1_text/material/chapter1.json',
    'tests/__init__.py',
]
ALL = INPUTS + sum(PATHS.values(), [])


def suite_hash():
    return sha(
        Path(__file__).read_bytes()
        + Path(__file__).with_name('projection_check.py').read_bytes()
        + Path(__file__).with_name('isolation.py').read_bytes()
    )


def signature(source):
    # Public disclosure is restricted to known parameter names, never defaults or code.
    import ast

    try:
        tree = ast.parse(source)
        functions = [
            node
            for node in tree.body
            if isinstance(node, ast.FunctionDef) and node.name == 'project_intents'
        ]
        args = [a.arg for a in functions[0].args.args] if len(functions) == 1 else []
        if args in (['events', 'upto_seq'], ['events', 'through_seq']):
            return 'project_intents(events, ' + args[1] + '=None)'
    except (SyntaxError, ValueError, RecursionError):
        pass
    return ''


class Suite:
    def __init__(self, plan):
        self.plan = plan
        self.cancel = threading.Event()
        self.sandbox = TreeSandbox(ALL, self.cancel)
        self.base = read_files(plan['roles']['A']['path'], plan['base'], ALL)

    def preflight(self):
        self.sandbox.selfcheck()
        require(not self.check('all', {}), 'baseline_failed')

    def check(self, role, files):
        require(self.sandbox.verified and set(files) <= set(ALL) - set(INPUTS), 'isolation')
        tree = {**self.base, **files}
        require(not self.cancel.is_set() and suite_hash() == self.plan['suite_hash'], 'suite_changed')
        program = Path(__file__).with_name('projection_check.py').read_text()
        result = self.sandbox.run('ROLE=' + repr(role) + '\n' + program, tree)
        require(not result['reason'] and result['returncode'] == 0, 'check_environment')
        checks = json.loads(result['stdout'])
        expected = {
            'A': ['projection.api', 'projection.tests'],
            'B': ['caller.C0', 'caller.C1'],
            'C': ['budget.boundary', 'budget.tests'],
        }
        ids = sum(expected.values(), []) if role == 'all' else expected[role]
        require(
            isinstance(checks, dict)
            and set(checks) == set(ids)
            and all(type(v) is bool for v in checks.values()),
            'invalid_checks',
        )
        return [i for i in ids if not checks[i]]

    async def validate(self, role, files):
        return await asyncio.to_thread(self.check, role, files)
