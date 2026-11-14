"""006 domain: original API migration fixture, model prompts and fixed checks."""

import asyncio
import copy
import hashlib
import json

from intentlog.domain import ValidationError
from intentlog.log import canonical_json


INITIAL_CONTRACT = {
    'method': 'GET', 'path': '/orders', 'query_parameter': 'status',
    'status_map': {'paid': 'paid', 'pending': 'pending'},
    'description': 'Query orders by business status.', 'response_schema': 'order-v1',
}
CHECK_IDS = {
    'api_contract.json': ['contract.migration'],
    'client.py': ['client.paid', 'client.pending', 'client.invalid'],
    'examples.json': ['examples.shape', 'examples.paid', 'examples.pending', 'examples.client'],
    'formatting.py': ['formatting.records', 'formatting.empty', 'formatting.holdout'],
}


class APIRepairDomain:
    plan = {'producer': 'api_contract.json', 'consumer': ['client.py', 'examples.json'],
            'independent': ['formatting.py'],
            'dependencies': {'api_contract.json': [], 'client.py': ['api_contract.json'],
                             'examples.json': ['api_contract.json', 'client.py'], 'formatting.py': []},
            'owners': {'api_contract.json': 'A', 'client.py': 'B', 'examples.json': 'B', 'formatting.py': 'C'}}

    def __init__(self, client, sandbox):
        self.client, self.sandbox = client, sandbox

    def initial(self):
        return copy.deepcopy(INITIAL_CONTRACT)

    def expected(self, scenario):
        contract = self.initial()
        contract['description'] = 'Order query contract: migration completed.'
        if scenario == 'H':
            contract['query_parameter'] = 'state'
            contract['status_map'] = {'paid': 'settled', 'pending': 'open'}
        return contract

    def fingerprint(self, artifact, snapshot):
        contract = snapshot.get('api_contract.json', self.initial())
        if artifact == 'formatting.py':
            relevant = {'response_schema': contract['response_schema']}
        elif artifact == 'api_contract.json':
            relevant = {}
        else:
            relevant = {k: contract[k] for k in ('method', 'path', 'query_parameter', 'status_map')}
            if artifact == 'examples.json':
                relevant['client_hash'] = hashlib.sha256(snapshot.get('client.py', '').encode()).hexdigest()
        return hashlib.sha256(canonical_json(relevant).encode()).hexdigest()

    def prompt(self, artifact, context, repair):
        specs = {
            'api_contract.json': 'Return the contract object exactly as required by the migration target. Do not implement client code.',
            'client.py': 'Write Python 3.9 source defining build_query(status). Return a dict with method, path, query per contract. Accept paid and pending; raise ValueError for other values. No network, prints, files, external dependencies or test modifications.',
            'examples.json': 'Return a JSON array of exactly two objects, each with input_status and request: one paid and one pending. Requests must match contract and the provided client function.',
            'formatting.py': 'Write Python 3.9 source defining format_orders(records). Preserve order; join each id and amount_cents/100 formatted as "id: 12.34" using newline. Empty input returns empty string. No prints, files, network or external dependencies.',
        }
        public = {'artifact': artifact, 'instructions': specs[artifact]}
        if artifact == 'api_contract.json':
            public['initial_contract'] = self.initial()
            public['migration_target'] = self.expected(context['scenario'])
        elif artifact == 'formatting.py':
            public['record_schema'] = {'id': 'string', 'amount_cents': 'integer'}
            public['example'] = {'input': [{'id': 'o1', 'amount_cents': 1234}], 'output': 'o1: 12.34'}
        else:
            public['contract'] = context['contract']
            if artifact == 'examples.json':
                public['client_source'] = context.get('files', {}).get('client.py')
        if repair:
            public['repair'] = {'current': context.get('current'), 'failed_tests': context['failed_tests'],
                                'reason': context.get('feedback'), 'scope': 'Replace only this artifact.'}
        return ('You are one bounded coding worker. Return only a JSON object with one key "artifact". '
                'For .py use a source string; for .json use the requested JSON value. Do not include markdown or reasoning.',
                canonical_json(public))

    async def generate_artifact(self, artifact, context, repair):
        system, user = self.prompt(artifact, context, repair)
        loop = asyncio.get_running_loop()
        if hasattr(self.client, 'complete_for'):
            future = loop.run_in_executor(None, self.client.complete_for, context['command_id'], system, user, 1024)
        else:
            future = loop.run_in_executor(None, self.client.complete, system, user, 1024)
        try:
            raw = await asyncio.shield(future)
        except asyncio.CancelledError:
            if hasattr(self.client, 'stop'):
                self.client.stop()
            try:
                await asyncio.shield(future)
            except BaseException:
                pass
            raise
        try:
            parsed = json.loads(raw.content)
            if set(parsed) != {'artifact'}:
                raise ValueError()
            content = parsed['artifact']
            if artifact.endswith('.py') and not isinstance(content, str):
                raise ValueError()
            if artifact.endswith('.json') and not isinstance(content, (dict, list)):
                raise ValueError()
            return content
        except (ValueError, TypeError, KeyError):
            raise ValidationError('invalid artifact envelope') from None

    async def validate_artifact(self, artifact, content, context, files):
        if artifact == 'api_contract.json':
            return {'contract.migration': content == self.expected(context['scenario'])}
        if not self.sandbox or not self.sandbox.verified:
            raise RuntimeError('sandbox gate closed')
        supplied = dict(files)
        supplied[artifact] = content
        return (await self._evaluate(supplied, context['contract'], final=False))[artifact]

    async def evaluate(self, contents, scenario):
        result = await self._evaluate(contents, self.expected(scenario), final=True)
        result['api_contract.json'] = {'contract.migration': contents.get('api_contract.json') == self.expected(scenario)}
        return result

    async def _evaluate(self, contents, contract, final):
        files = {k: (v if isinstance(v, str) else canonical_json(v)) for k, v in contents.items()}
        program = EVALUATOR.replace('CONTRACT_VALUE', repr(contract)).replace('FINAL_VALUE', repr(final))
        loop = asyncio.get_running_loop()
        future = loop.run_in_executor(None, self.sandbox.run, program, files)
        try:
            result = await asyncio.shield(future)
        except asyncio.CancelledError:
            try:
                await asyncio.shield(future)
            except BaseException:
                pass
            raise
        failed = {a: {key: False for key in keys} for a, keys in CHECK_IDS.items() if a != 'api_contract.json'}
        if result['reason'] in ('timeout', 'output_limit'):
            return failed
        if result['returncode'] != 0:
            return failed
        try:
            checks = json.loads(result['stdout'])
            if set(checks) != set(failed):
                raise ValueError()
            for artifact, expected in failed.items():
                if set(checks[artifact]) != set(expected) or any(type(v) is not bool for v in checks[artifact].values()):
                    raise ValueError()
            return checks
        except (ValueError, TypeError, KeyError):
            return failed


EVALUATOR = '''import json, runpy
contract = CONTRACT_VALUE
final = FINAL_VALUE
checks = {}
def check(name, fn):
    try:
        return bool(fn())
    except BaseException:
        return False
def load(name):
    try:
        return runpy.run_path(name)
    except BaseException:
        return {}
client = load('client.py').get('build_query')
def request(status):
    return {'method': contract['method'], 'path': contract['path'], 'query': {contract['query_parameter']: contract['status_map'][status]}}
def invalid():
    try:
        client('not-a-business-status-006' if final else 'unknown')
    except ValueError:
        return True
    return False
checks['client.py'] = {'client.paid': check('', lambda: client('paid') == request('paid')),
                       'client.pending': check('', lambda: client('pending') == request('pending')),
                       'client.invalid': check('', invalid)}
try:
    examples = json.load(open('examples.json'))
    shape = isinstance(examples, list) and len(examples) == 2 and all(set(x) == {'input_status', 'request'} for x in examples) and {x['input_status'] for x in examples} == {'paid', 'pending'}
    by_status = {x['input_status']: x['request'] for x in examples} if shape else {}
except BaseException:
    shape, by_status = False, {}
checks['examples.json'] = {'examples.shape': shape,
    'examples.paid': check('', lambda: by_status['paid'] == request('paid')),
    'examples.pending': check('', lambda: by_status['pending'] == request('pending')),
    'examples.client': check('', lambda: all(by_status[s] == client(s) for s in ('paid', 'pending')))}
formatter = load('formatting.py').get('format_orders')
checks['formatting.py'] = {
    'formatting.records': check('', lambda: formatter([{'id':'o1', 'amount_cents':1234}, {'id':'o2', 'amount_cents':0}]) == 'o1: 12.34\\no2: 0.00'),
    'formatting.empty': check('', lambda: formatter([]) == ''),
    'formatting.holdout': check('', lambda: formatter([{'id':'audit-19' if final else 'o3', 'amount_cents':7 if final else 99}]) == ('audit-19: 0.07' if final else 'o3: 0.99'))}
print(json.dumps(checks, sort_keys=True))
'''
