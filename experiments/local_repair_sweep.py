"""006 approved pilot/grid. Per-HTTP durable reservations, never raw responses."""

import argparse
import asyncio
from decimal import Decimal
import fcntl
import hashlib
import json
import os
from pathlib import Path
import sys
import threading
import time

if __package__ in (None, ''):
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from domains.d2_api import APIRepairDomain, CHECK_IDS
from experiments.local_repair_sandbox import Sandbox
from intentlog.deepseek import DeepSeekClient
from intentlog.domain import BudgetError, ModelTransportError
from intentlog.local_repair import ArtifactStore, run_repair
from intentlog.log import EventLog, canonical_json


REQUEST_RESERVE = Decimal('0.0294912')


class PhaseBudget:
    def __init__(self, path, total_limit=Decimal('30')):
        self.path, self.total_limit = Path(path), Decimal(total_limit)
        self.lock = threading.Lock()
        self.records = []
        if self.path.exists():
            for line in self.path.read_text().splitlines():
                self.records.append(json.loads(line))

    def append(self, record):
        record = dict(record, ts=time.monotonic(), wall_ts=time.time())
        self.path.parent.mkdir(parents=True, exist_ok=True)
        with self.path.open('a') as handle:
            handle.write(canonical_json(record) + '\n')
            handle.flush()
            os.fsync(handle.fileno())
        self.records.append(record)
        return record

    def summary(self, run_id=None, stage=None):
        records = [r for r in self.records if (run_id is None or r.get('run_id') == run_id)
                   and (stage is None or r.get('stage') == stage)]
        starts = {r['request_id']: r for r in records if r['kind'] == 'request_started'}
        ends = {r['request_id']: r for r in records if r['kind'] == 'request_finished'}
        spent = Decimal('0')
        reserved = Decimal('0')
        input_tokens = output_tokens = unknown = 0
        for request_id, start in starts.items():
            end = ends.get(request_id, {})
            usage = end.get('usage')
            if usage is None:
                reserved += Decimal(start['reserved_cny'])
                unknown += 1
            else:
                input_tokens += usage['prompt_tokens']
                output_tokens += usage['completion_tokens']
                spent += (Decimal(usage['prompt_tokens'])*Decimal('.30') +
                          Decimal(usage['completion_tokens'])*Decimal('1.20')) / 1000000 * 8
        return {'http_attempts': len(starts), 'unknown_usage_calls': unknown,
                'prompt_tokens': input_tokens, 'completion_tokens': output_tokens,
                'accounted_cny': str(spent), 'reserved_cny': str(reserved)}

    def reserve(self, run_id, stage, prompt_hash, command_id=None):
        waiting = time.monotonic()
        with self.lock:
            for owner, phase, cap in [(None, None, self.total_limit), (run_id, None, Decimal('1.50')),
                                      (None, 'pilot', Decimal('3'))] if stage == 'pilot' else [
                                          (None, None, self.total_limit), (run_id, None, Decimal('1.50'))]:
                summary = self.summary(owner, phase)
                if Decimal(summary['accounted_cny']) + Decimal(summary['reserved_cny']) + REQUEST_RESERVE > cap:
                    raise BudgetError('006 local budget gate refused request')
            if self.summary(run_id)['http_attempts'] >= 48:
                raise BudgetError('006 HTTP attempt cap reached')
            request_id = len([r for r in self.records if r['kind'] == 'request_started']) + 1
            self.append({'kind': 'request_started', 'request_id': request_id, 'run_id': run_id,
                         'stage': stage, 'command_id': command_id, 'prompt_hash': prompt_hash,
                         'budget_wait_s': time.monotonic()-waiting, 'reserved_cny': str(REQUEST_RESERVE)})
            return request_id

    def settle(self, request_id, run_id, stage, usage, reason, elapsed):
        with self.lock:
            self.append({'kind': 'request_finished', 'request_id': request_id, 'run_id': run_id,
                         'stage': stage, 'usage': usage, 'reason': reason, 'elapsed_s': elapsed})


class MeteredClient:
    def __init__(self, client, ledger, run_id, stage, sleeper=time.sleep):
        self.client, self.ledger, self.run_id, self.stage = client, ledger, run_id, stage
        self.sleeper = sleeper
        self.cancelled = threading.Event()
        self.logical_calls = 0

    def stop(self):
        self.cancelled.set()

    def complete(self, system, user, max_tokens):
        return self.complete_for(None, system, user, max_tokens)

    def complete_for(self, command_id, system, user, max_tokens):
        # Same documented estimator as older experiments; conservative fixed 8192 reservation.
        estimate = int((len(system) + len(user) + 1000) * .4 + .999)
        if estimate > 8192 or max_tokens > 1024:
            raise BudgetError('006 input/output planning cap exceeded')
        with self.ledger.lock:
            self.logical_calls += 1
            if self.logical_calls > 12:
                raise BudgetError('006 logical call cap exceeded')
        prompt_hash = hashlib.sha256((system + '\0' + user).encode()).hexdigest()
        for attempt in range(4):
            if self.cancelled.is_set():
                raise RuntimeError('006 cancelled request')
            request_id = self.ledger.reserve(self.run_id, self.stage, prompt_hash, command_id)
            started = time.monotonic()
            try:
                raw = self.client.complete(system, user, max_tokens)
            except BaseException as error:
                usage = getattr(error, 'usage', None)
                self.ledger.settle(request_id, self.run_id, self.stage, usage,
                                   type(error).__name__, time.monotonic()-started)
                retryable = isinstance(error, ModelTransportError) and (
                    error.status is None or error.status == 429 or error.status >= 500)
                if retryable and attempt < 3 and not self.cancelled.is_set():
                    self.sleeper(2**attempt)
                    continue
                raise
            self.ledger.settle(request_id, self.run_id, self.stage, raw.usage, 'success', time.monotonic()-started)
            if raw.usage['prompt_tokens'] > 8192:
                raise BudgetError('006 observed input exceeded approved planning cap')
            return raw


def configurations(pilot=False):
    if pilot:
        return [('L', 'H', 1), ('L', 'N', 1)]
    return [(arm, scenario, repeat) for repeat in (1, 2)
            for scenario in (('H', 'N') if repeat == 1 else ('N', 'H'))
            for arm in (('S', 'E', 'M', 'L') if repeat == 1 else ('L', 'M', 'E', 'S'))]


def preflight():
    domain = APIRepairDomain(None, None)
    largest = 0
    for artifact in domain.plan['owners']:
        for repair in (False, True):
            ctx = {'scenario': 'H', 'contract': domain.expected('H'),
                   'files': {'client.py': '# comment\n' + 'x'*16000},
                   'current': ('# comment\n' + 'x'*16000) if artifact.endswith('.py') else [
                       {'input_status': s, 'request': {'method': 'GET', 'path': '/orders',
                        'query': {'state': domain.expected('H')['status_map'][s]}}} for s in ('paid','pending')],
                   'failed_tests': CHECK_IDS[artifact], 'feedback': {'changed': True, 'through_seq': 100}}
            system, user = domain.prompt(artifact, ctx, repair)
            largest = max(largest, int((len(system)+len(user)+1000)*.4+.999))
    if largest > 8192:
        raise BudgetError('006 offline prompt shape exceeds input planning cap')
    return {'largest_estimated_input': largest, 'input_plan': 8192, 'max_output': 1024,
            'max_logical_calls': 12, 'max_http_attempts': 48,
            'max_run_cny': str(REQUEST_RESERVE*48), 'max_stage_cny': str(REQUEST_RESERVE*48*18),
            'total_gate_cny': '30', 'run_gate_cny': '1.50', 'pilot_gate_cny': '3',
            'prices_usd_per_million': {'input_cache_miss_peak': '.30', 'output_peak': '1.20'},
            'planning_usd_cny': '8', 'estimator': 'ceil((system_chars+user_chars+1000)*0.4); not a billing guarantee'}


def source_hashes():
    paths = ['experiments/local_repair_sweep.py', 'experiments/local_repair_sandbox.py',
             'intentlog/local_repair.py', 'intentlog/deepseek.py', 'intentlog/log.py', 'domains/d2_api/__init__.py']
    return {p: hashlib.sha256(Path(p).read_bytes()).hexdigest() for p in paths}


def run_grid(out, pilot, ledger_path):
    out = Path(out)
    if out.exists():
        raise FileExistsError('006 output directory exists')
    estimate = preflight()
    sandbox = Sandbox()
    isolation = sandbox.selfcheck()
    if not os.environ.get('DEEPSEEK_API_KEY'):
        raise RuntimeError('DEEPSEEK_API_KEY is not configured')
    ledger_path = Path(ledger_path)
    ledger_path.parent.mkdir(parents=True, exist_ok=True)
    with ledger_path.with_suffix('.lock').open('a') as lock:
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        ledger = PhaseBudget(ledger_path)
        stage = 'pilot' if pilot else 'grid'
        if any(r['kind'] == 'scan_started' and r['stage'] == stage for r in ledger.records):
            raise RuntimeError('006 scan already attempted; no automatic rerun')
        if not pilot and not any(r['kind'] == 'pilot_passed' for r in ledger.records):
            raise RuntimeError('006 pilot gate not satisfied')
        hashes = source_hashes()
        frozen = next((r['source_hashes'] for r in ledger.records if r['kind'] == 'scan_started'), hashes)
        if frozen != hashes:
            raise RuntimeError('006 implementation changed after pilot; stop for review')
        out.mkdir()
        config = {'protocol': 'live-local-repair-v1', 'stage': stage, 'jobs': configurations(pilot),
                  'model_alias': 'deepseek-flash', 'temperature': 0, 'thinking': False,
                  'source_hashes': hashes, 'test_ids': CHECK_IDS, 'budget': estimate, 'sandbox': isolation}
        (out/'config.json').write_text(json.dumps(config, indent=2))
        ledger.append({'kind': 'scan_started', 'stage': stage, 'source_hashes': hashes, 'out': str(out)})
        rows = []
        try:
            for arm, scenario, repeat in configurations(pilot):
                if sum(r['kind'] == 'run_started' for r in ledger.records) >= 18:
                    raise BudgetError('006 stage run cap reached')
                run_id = '{}-{}-{}-r{}'.format(stage, arm, scenario, repeat)
                ledger.append({'kind': 'run_started', 'stage': stage, 'run_id': run_id,
                               'arm': arm, 'scenario': scenario, 'repeat': repeat})
                log = EventLog(out/(run_id+'.sqlite'))
                client = MeteredClient(DeepSeekClient(), ledger, run_id, stage)
                domain = APIRepairDomain(client, sandbox)
                store = ArtifactStore(out/(run_id+'-artifacts'), domain.plan['owners'])
                try:
                    row = asyncio.run(run_repair(log, domain, run_id, arm, scenario, store))
                    events = log.read(run_id)
                    row.update(ledger.summary(run_id))
                    row['run_id'], row['repeat'] = run_id, repeat
                    row['feedback_count'] = sum(e['type'] == 'feedback_delivered' for e in events)
                    row['c_feedback'] = sum(e['type'] == 'feedback_delivered' and e['payload']['worker_id'] == 'C'
                                            and e['payload'].get('changed') for e in events)
                    row['impacts'] = sum(e['type'] == 'impact_recorded' for e in events)
                    row['repaired_artifacts'] = sum(e['type'] == 'repair_resolved' and e['payload']['outcome'] == 'repaired' for e in events)
                    rows.append(row)
                    ledger.append({'kind': 'run_finished', 'stage': stage, 'run_id': run_id, 'row': row})
                    (out/'partial-results.json').write_text(json.dumps(rows, indent=2))
                    print(json.dumps(row, sort_keys=True), flush=True)
                finally:
                    client.stop()
                    log.close()
                if pilot and (row['completed_artifacts'] != 4 or row['test_failed'] or row['c_feedback']
                              or row['unknown_usage_calls'] or Decimal(row['reserved_cny'])
                              or (scenario == 'H' and (not row['impacts'] or not row['repaired_artifacts']))
                              or (scenario == 'N' and row['repairs'])):
                    raise RuntimeError('006 pilot operational gate not met; no grid')
        except BaseException as error:
            ledger.append({'kind': 'scan_stopped', 'stage': stage, 'reason': type(error).__name__})
            (out/'interrupted.json').write_text(json.dumps({'reason': type(error).__name__, 'finished': len(rows),
                  'planned': len(configurations(pilot)), 'phase_budget': ledger.summary()}, indent=2))
            raise
        (out/'results.json').write_text(json.dumps({'rows': rows, 'phase_budget': ledger.summary()}, indent=2))
        summary = ['# 006 '+stage, '', '| arm | scenario | repeat | complete/4 | failed tests | repairs | seconds | CNY |',
                   '|---|---|---:|---:|---:|---:|---:|---:|']
        summary += ['| {arm} | {scenario} | {repeat} | {completed_artifacts}/4 | {test_failed} | {repairs} | {elapsed_s:.3f} | {accounted_cny} |'.format(**r) for r in rows]
        summary += ['', 'Controlled schedules; exploratory only. Direct-message baseline retains the same passive audit log.',
                    'Usage-based local estimates are not provider bills. Human code review is separate.']
        (out/'summary.md').write_text('\n'.join(summary)+'\n')
        if pilot:
            ledger.append({'kind': 'pilot_passed', 'stage': stage})
        return rows


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument('--pilot', action='store_true')
    parser.add_argument('--preflight', action='store_true')
    parser.add_argument('--out')
    parser.add_argument('--ledger', default='artifacts/local-repair-006-budget.jsonl')
    args = parser.parse_args()
    if args.preflight:
        print(json.dumps(preflight(), sort_keys=True))
        return
    if not args.out:
        parser.error('--out required')
    run_grid(args.out, args.pilot, args.ledger)


if __name__ == '__main__':
    main()
