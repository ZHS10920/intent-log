"""007 timing fixtures and separately budgeted natural experiment (API fixture unchanged)."""

import argparse
import asyncio
from decimal import Decimal
import fcntl
import hashlib
import json
import os
from pathlib import Path
import sys

if __package__ in (None, ''):
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from domains.d2_api import APIRepairDomain, CHECK_IDS
from experiments.local_repair_sandbox import Sandbox
from experiments.local_repair_sweep import PhaseBudget, MeteredClient, REQUEST_RESERVE
from intentlog.deepseek import DeepSeekClient
from intentlog.domain import BudgetError
from intentlog.local_repair import ArtifactStore
from intentlog.log import EventLog
from intentlog.reactive_repair import run_reactive

class TimingPlan:
    def __init__(self, name):
        if name not in ('H1', 'H2', 'H3', 'H4', 'N4'):
            raise ValueError('invalid timing plan')
        self.name = name
        self.mode = 'controlled-late-probe' if name in ('H4', 'N4') else 'controlled-offline'

    async def __call__(self, point, artifact, run):
        producer, first, second = run.producer, *run.plan['consumer']
        owner = run.plan['owners'][first]
        if self.name == 'H1' and point == 'read' and artifact == first:
            await run.published[producer].wait()
        if self.name == 'H2':
            if point == 'publish' and artifact == producer:
                await run.generating[first].wait()
            if point == 'generate' and artifact == first and not run.attempts.get(first):
                await run.published[producer].wait()
        if self.name == 'H3':
            if point == 'publish' and artifact == producer:
                await run.published[first].wait()
            if point == 'read' and artifact == second:
                await run.published[producer].wait()
        if self.name in ('H4', 'N4') and point == 'publish' and artifact == producer:
            await run.initial_done[owner].wait()


def offline_configurations():
    return [(arm, 'N' if timing == 'N4' else 'H', timing)
            for arm in ('E', 'M', 'L') for timing in ('H1', 'H2', 'H3', 'H4', 'N4')] + [
                ('S', 'H', None), ('S', 'N', None)]


def configurations(pilot=False):
    if pilot:
        return [('L', 'H', 1, 'H4'), ('L', 'N', 1, 'N4')]
    return [(arm, scenario, repeat, None) for repeat in (1, 2)
            for scenario in (('H', 'N') if repeat == 1 else ('N', 'H'))
            for arm in (('S', 'E', 'M', 'L') if repeat == 1 else ('L', 'M', 'E', 'S'))]


def baseline_hashes():
    path = Path('artifacts/local-repair-grid-2026-11-09/config.json')
    expected = json.loads(path.read_text())['source_hashes']
    for name, value in expected.items():
        if hashlib.sha256(Path(name).read_bytes()).hexdigest() != value:
            raise RuntimeError('007 frozen 006 source changed')
    return expected


def source_hashes():
    paths = list(baseline_hashes()) + ['experiments/reactive_repair_sweep.py',
                                    'experiments/local_repair_sweep.py', 'intentlog/reactive_repair.py']
    return {name: hashlib.sha256(Path(name).read_bytes()).hexdigest() for name in paths}


def preflight():
    baseline_hashes()
    domain = APIRepairDomain(None, None)
    largest = 0
    for artifact in domain.plan['owners']:
        for repair in (False, True):
            context = {'scenario': 'H', 'contract': domain.expected('H'),
                'files': {'client.py': '# comment\n'+'x'*16300},
                'current': '# comment\n'+'x'*16300 if artifact.endswith('.py') else [
                    {'input_status': s, 'request': {'method': 'GET', 'path': '/orders',
                     'query': {'state': domain.expected('H')['status_map'][s]}}} for s in ('paid', 'pending')],
                'failed_tests': CHECK_IDS[artifact],
                'feedback': {'changed': True, 'through_seq': 999, 'change_seqs': list(range(12)),
                             'old_fingerprint': 'x'*64, 'new_fingerprint': 'y'*64}}
            system, user = domain.prompt(artifact, context, repair)
            largest = max(largest, int((len(system)+len(user)+1000)*.4+.999))
    if largest > 8192:
        raise BudgetError('007 prompt shape exceeds approved input planning cap')
    return {'largest_estimated_input': largest, 'input_plan': 8192, 'max_output': 1024,
            'max_logical_calls': 12, 'max_http_attempts': 48, 'max_run_cny': str(REQUEST_RESERVE*48),
            'max_stage_cny': str(REQUEST_RESERVE*48*18), 'total_gate_cny': '30',
            'run_gate_cny': '1.50', 'pilot_gate_cny': '3',
            'prices_usd_per_million': {'input_cache_miss_peak': '.30', 'output_peak': '1.20'},
            'planning_usd_cny': '8', 'estimator': 'ceil((system_chars+user_chars+1000)*0.4); not a billing guarantee'}


def run_grid(out, pilot, ledger_path, domain_factory=APIRepairDomain, sandbox_factory=Sandbox,
             client_factory=DeepSeekClient, progress=True):
    out = Path(out)
    if out.exists():
        raise FileExistsError('007 output directory exists')
    estimate = preflight()
    sandbox = sandbox_factory()
    isolation = sandbox.selfcheck()
    if not isolation.get('verified'):
        raise RuntimeError('007 sandbox gate closed')
    if not os.environ.get('DEEPSEEK_API_KEY'):
        raise RuntimeError('DEEPSEEK_API_KEY is not configured')
    ledger_path = Path(ledger_path)
    ledger_path.parent.mkdir(parents=True, exist_ok=True)
    with ledger_path.with_suffix('.lock').open('a') as lock:
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        ledger = PhaseBudget(ledger_path)
        stage = 'pilot' if pilot else 'grid'
        if any(r['kind'] == 'scan_started' and r['stage'] == stage for r in ledger.records):
            raise RuntimeError('007 scan already attempted; no automatic rerun')
        if not pilot and not any(r['kind'] == 'pilot_passed' for r in ledger.records):
            raise RuntimeError('007 late pilot gate not satisfied')
        used = ledger.summary()
        if Decimal(used['accounted_cny'])+Decimal(used['reserved_cny'])+REQUEST_RESERVE*48*len(configurations(pilot)) > Decimal('30'):
            raise BudgetError('007 remaining phase budget insufficient for planned scan')
        hashes = source_hashes()
        frozen = next((r['source_hashes'] for r in ledger.records if r['kind'] == 'scan_started'), hashes)
        if hashes != frozen:
            raise RuntimeError('007 implementation changed after pilot')
        out.mkdir()
        config = {'protocol': 'live-local-repair-v2', 'stage': stage, 'jobs': configurations(pilot),
                  'model_alias': 'deepseek-flash', 'temperature': 0, 'thinking': False,
                  'source_hashes': hashes, 'baseline_006_hashes': baseline_hashes(), 'test_ids': CHECK_IDS,
                  'sandbox': isolation, 'budget': estimate,
                  'schedule': 'controlled-late-probe' if pilot else 'natural'}
        (out/'config.json').write_text(json.dumps(config, indent=2))
        ledger.append({'kind': 'scan_started', 'stage': stage, 'spec': '007', 'source_hashes': hashes, 'out': str(out)})
        rows = []
        try:
            for arm, scenario, repeat, timing in configurations(pilot):
                if sum(r['kind'] == 'run_started' for r in ledger.records) >= 18:
                    raise BudgetError('007 real run cap reached')
                run_id = '007-{}-{}-{}-r{}'.format(stage, arm, scenario, repeat)
                ledger.append({'kind': 'run_started', 'stage': stage, 'spec': '007', 'run_id': run_id,
                               'arm': arm, 'scenario': scenario, 'repeat': repeat})
                log = EventLog(out/(run_id+'.sqlite'))
                client = MeteredClient(client_factory(), ledger, run_id, stage)
                domain = domain_factory(client, sandbox)
                store = ArtifactStore(out/(run_id+'-artifacts'), domain.plan['owners'])
                try:
                    row = asyncio.run(run_reactive(log, domain, run_id, arm, scenario, store,
                                      schedule=TimingPlan(timing) if timing else None))
                    events = log.read(run_id)
                    if row['logical_calls'] != client.logical_calls:
                        raise RuntimeError('007 logical request accounting mismatch')
                    row.update(ledger.summary(run_id))
                    row.update({'run_id': run_id, 'repeat': repeat,
                        'c_feedback': sum(e['type'] == 'feedback_delivered' and e['payload']['worker_id'] == 'C'
                                           and e['payload'].get('changed') for e in events),
                        'impacts': sum(e['type'] == 'impact_recorded' for e in events),
                        'repaired_episodes': sum(e['type'] == 'repair_resolved' and e['payload']['outcome'] == 'repaired' for e in events),
                        'change_repairs': sum(e['type'] == 'repair_requested' and e['payload'].get('dependency_changed') for e in events)})
                    rows.append(row)
                    ledger.append({'kind': 'run_finished', 'stage': stage, 'spec': '007', 'run_id': run_id, 'row': row})
                    (out/'partial-results.json').write_text(json.dumps(rows, indent=2))
                    if progress:
                        print(json.dumps(row, sort_keys=True), flush=True)
                finally:
                    client.stop()
                    log.close()
                if pilot and (row['outcome'] != 'complete' or row['c_feedback'] or row['unknown_usage_calls']
                              or Decimal(row['reserved_cny'])
                              or (scenario == 'H' and (row['exposure'] != 'after_consumer_done' or not row['reactivation_jobs'] or row['repaired_episodes'] < 2))
                              or (scenario == 'N' and row['change_repairs'])):
                    raise RuntimeError('007 late pilot operational gate not met; stop')
        except BaseException as error:
            ledger.append({'kind': 'scan_stopped', 'stage': stage, 'spec': '007', 'reason': type(error).__name__})
            (out/'interrupted.json').write_text(json.dumps({'reason': type(error).__name__, 'finished': len(rows),
                 'planned': len(configurations(pilot)), 'phase_budget': ledger.summary()}, indent=2))
            raise
        (out/'results.json').write_text(json.dumps({'rows': rows, 'phase_budget': ledger.summary()}, indent=2))
        lines = ['# 007 '+stage, '', '| arm | scenario | repeat | complete/4 | repairs | exposure | seconds | CNY |',
                 '|---|---|---:|---:|---:|---|---:|---:|']
        lines += ['| {arm} | {scenario} | {repeat} | {completed_artifacts}/4 | {repairs} | {exposure} | {elapsed_s:.3f} | {accounted_cny} |'.format(**r) for r in rows]
        lines += ['', 'Pilot is a controlled late probe; formal grid has no experimental timing barriers.',
                  'Natural absence of exposure is not a repair success. Human review is separate.']
        (out/'summary.md').write_text('\n'.join(lines)+'\n')
        if pilot:
            ledger.append({'kind': 'pilot_passed', 'stage': stage, 'spec': '007'})
        return rows


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument('--pilot', action='store_true')
    parser.add_argument('--preflight', action='store_true')
    parser.add_argument('--out')
    parser.add_argument('--ledger', default='artifacts/007-reactive-budget.jsonl')
    args = parser.parse_args()
    if args.preflight:
        print(json.dumps(preflight(), sort_keys=True))
    else:
        if not args.out:
            parser.error('--out required')
        run_grid(args.out, args.pilot, args.ledger)


if __name__ == '__main__':
    main()
