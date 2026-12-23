"""Fixed assertion runner. Executed only in a disposable OS sandbox with ROLE set."""

import asyncio
import hashlib
import io
import json
import os
import sys
import unittest
from decimal import Decimal

sys.path.insert(0, os.getcwd())
ROLE = globals().get('ROLE')
checks = {}


def check(name, fn):
    try:
        checks[name] = fn() is True
    except Exception:
        checks[name] = False


def tests(name):
    suite = unittest.defaultTestLoader.loadTestsFromName(name)
    result = unittest.TextTestRunner(stream=io.StringIO()).run(suite)
    return result.wasSuccessful() and result.testsRun >= 2 and not result.skipped


def projection():
    from intentlog.log import project_intents

    rows = [dict(seq=i, type='committed', payload=dict(intent=i)) for i in range(1, 4)]
    return project_intents(rows, 2) == [1, 2] and project_intents(rows) == [1, 2, 3]


def caller(variant):
    from domains.d4_sim import D4Sim
    from intentlog.coordinator import run_once
    from intentlog.log import EventLog

    log = EventLog(':memory:')
    try:
        rows = asyncio.run(run_once(log, D4Sim(m=4, p=1, q=0, seed=7), 'check', 5, 2, variant))
        starts = [e for e in rows if e['type'] == 'worker_started']
        commits = [e for e in rows if e['type'] == 'committed']
        assert len(starts) == len(commits) == 5 and rows[-1]['type'] == 'run_finished'
        assert min(e['seq'] for e in commits) < max(e['seq'] for e in starts)
        for start in starts:
            data = start['payload']
            assert data['based_on_seq'] == start['seq'] - 1
            earlier = [e['payload']['intent'] for e in commits if e['seq'] < start['seq']]
            raw = json.dumps(
                earlier if variant == 'C1' else [],
                ensure_ascii=False,
                sort_keys=True,
                separators=(',', ':'),
            ).encode()
            assert data['projection_hash'] == hashlib.sha256(raw).hexdigest()
        return True
    finally:
        log.close()


def budget():
    from intentlog.budget import require_budget
    from intentlog.domain import BudgetError

    limit = Decimal(2)
    require_budget(limit, scan_limit=limit, run_estimates=[limit], run_limit=limit)
    try:
        require_budget(limit + Decimal('.01'), scan_limit=limit, run_estimates=[limit], run_limit=limit)
    except BudgetError:
        return True
    return False


if __name__ == '__main__':
    if ROLE in ('A', 'all'):
        check('projection.api', projection)
        check('projection.tests', lambda: tests('tests.test_log'))
    if ROLE in ('B', 'all'):
        for variant in ('C0', 'C1'):
            check('caller.' + variant, lambda variant=variant: caller(variant))
    if ROLE in ('C', 'all'):
        check('budget.boundary', budget)
        check('budget.tests', lambda: tests('tests.test_budget'))
    print(json.dumps(checks))
