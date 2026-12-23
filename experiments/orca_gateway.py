"""012 AC-08c. One local, capability-scoped Messages endpoint. No body logging."""

import asyncio
import http.client
import json
import secrets
import ssl

MODEL = 'deepseek-flash'
LIMIT = 20_000_000  # micro CNY
RESERVE = 2 * 1_048_576 + 8 * 393_216


class Refused(Exception):
    pass


def check(condition, reason):
    if not condition:
        raise Refused(reason)


def usage_cost(usage):
    check(isinstance(usage, dict), 'missing_usage')
    counts = [
        usage.get('input_tokens'),
        usage.get('output_tokens'),
        usage.get('cache_read_input_tokens', 0),
        usage.get('cache_creation_input_tokens', 0),
    ]
    check(all(type(n) is int and n >= 0 for n in counts), 'invalid_usage')
    inp, out, read, create = counts
    check(inp + read + create <= 1048576 and out <= 393216, 'usage_limit')
    return 2 * (inp + read + create) + 8 * out


class Budget:
    """Single coordinator loop. All rounds share a locked, append-only ledger."""

    reservation = RESERVE
    output_limit = 393216

    def __init__(self, log, run, *, limit=LIMIT):
        check(type(limit) is int and 0 < limit <= LIMIT, 'budget_limit')
        self.limit = limit
        self.log, self.run = log, run
        self.spent = 0
        self.counts = {}
        self.pending = {}
        self.frozen = set()
        self.changed = asyncio.Event()
        self.stopped = False
        for row in log.read('api'):
            p = row['payload']
            if row['type'] == 'reserved':
                self.pending[row['seq']] = p['attempt']
                if p['run'] == run:
                    self.counts[p['attempt']] = self.counts.get(p['attempt'], 0) + 1
            elif row['type'] == 'settled':
                self.pending.pop(p['request'])
                self.spent += p['micro_cny']
        check(not self.pending, 'prior_unknown')

    @property
    def held(self):
        return len(self.pending) * self.reservation

    def stop(self):
        self.stopped = True
        self.changed.set()

    async def reserve(self, attempt, guard=None, *, body=None):
        while True:
            if guard:
                guard()
            check(not self.stopped and attempt not in self.pending.values(), 'closed_or_busy')
            check(self.counts.get(attempt, 0) < 6 and sum(self.counts.values()) < 24, 'request_limit')
            check(self.spent + self.reservation <= self.limit, 'budget_limit')
            if self.spent + self.held + self.reservation <= self.limit:
                break
            self.changed.clear()
            await self.changed.wait()
        row = self.log.append('api', 'reserved', dict(run=self.run, attempt=attempt, micro_cny=self.reservation))
        self.pending[row['seq']] = attempt
        self.counts[attempt] = self.counts.get(attempt, 0) + 1
        return row['seq']

    def unknown(self, request):
        self.stop()
        check(request in self.pending and request not in self.frozen, 'unknown_request')
        self.log.append('api', 'unknown', dict(run=self.run, request=request, micro_cny=self.reservation))
        self.frozen.add(request)

    def settle(self, request, usage):
        check(request in self.pending and request not in self.frozen, 'unknown_request')
        try:
            cost = usage_cost(usage)
            check(usage['output_tokens'] <= self.output_limit and cost <= self.reservation, 'usage_limit')
        except Refused:
            self.stop()
            raise
        fields = {
            k: usage[k]
            for k in (
                'input_tokens',
                'output_tokens',
                'cache_read_input_tokens',
                'cache_creation_input_tokens',
            )
            if k in usage
        }
        self.log.append(
            'api', 'settled', dict(request=request, run=self.run, usage=fields, micro_cny=cost)
        )
        self.spent += cost
        self.pending.pop(request)
        self.changed.set()


def deepseek(key):
    def send(body):
        connection = http.client.HTTPSConnection(
            'api.deepseek.com', timeout=80, context=ssl.create_default_context()
        )
        try:
            connection.request(
                'POST',
                '/anthropic/v1/messages',
                json.dumps(body).encode(),
                {
                    'Authorization': 'Bearer ' + key,
                    'Content-Type': 'application/json',
                    'anthropic-version': '2023-06-01',
                },
            )
            response = connection.getresponse()
            check(response.status == 200, 'upstream_http_' + str(response.status))
            return json.loads(response.read(2_000_000))
        finally:
            connection.close()

    return send


def events(answer):
    """Buffer one complete, metered upstream message before local SSE delivery."""

    def frame(kind, **fields):
        return 'event: ' + kind + '\ndata: ' + json.dumps(dict(type=kind, **fields)) + '\n\n'

    usage = answer['usage']
    yield frame(
        'message_start',
        message=dict(answer, content=[], stop_reason=None, usage=dict(usage, output_tokens=0)),
    )
    for i, block in enumerate(answer['content']):
        if block['type'] == 'text':
            start = dict(type='text', text='')
            delta = dict(type='text_delta', text=block['text'])
        else:
            start = dict(block, input={})
            delta = dict(type='input_json_delta', partial_json=json.dumps(block['input']))
        yield frame('content_block_start', index=i, content_block=start)
        yield frame('content_block_delta', index=i, delta=delta)
        yield frame('content_block_stop', index=i)
    yield frame(
        'message_delta', delta=dict(stop_reason=answer['stop_reason'], stop_sequence=None), usage=usage
    )
    yield frame('message_stop')


class Gateway:
    def __init__(self, budget, send):
        self.budget, self.send = budget, send
        self.jobs = {}
        self.active = set()
        self.errors = []
        self.server = None
        self.guard = None

    def register(self, attempt, task, paths):
        key = secrets.token_hex(32)
        self.jobs[key] = dict(attempt=attempt, task=task, paths=set(paths), history=[], writes=set())
        return key

    def revoke(self, key):
        self.jobs.pop(key, None)
        self.budget.changed.set()

    def payload(self, job, request):
        check(request.get('model') == MODEL, 'model')
        tools = request.get('tools', [])
        check(len(tools) == 1 and tools[0].get('name') == 'Write' and not tools[0].get('type'), 'tool')
        messages = [m for m in request.get('messages', []) if m.get('role') != 'system']
        check(messages and messages[-1].get('role') == 'user', 'no_user_input')
        # Build upstream messages solely from the authorized task, previous provider
        # blocks and fixed outcome codes. No CLI system metadata, paths or raw tool output.
        history = job['history']
        if not history:
            check(
                job['task'] in str(messages[-1]['content'])
                or job['task']
                in ''.join(x.get('text', '') for x in messages[-1]['content'] if isinstance(x, dict)),
                'wrong_task',
            )
            user = job['task']
        else:
            check(history[-1]['role'] == 'assistant', 'pending_result')
            calls = {x['id']: x for x in history[-1]['content'] if x['type'] == 'tool_use'}
            user = []
            for x in messages[-1]['content']:
                if not isinstance(x, dict) or x.get('type') != 'tool_result':
                    continue
                tool = calls.pop(x['tool_use_id'], None)
                check(tool is not None, 'stale_result')
                error = bool(x.get('is_error', False))
                if not error:
                    job['writes'].add(tool['input']['file_path'])
                user.append(
                    dict(
                        type='tool_result',
                        tool_use_id=tool['id'],
                        is_error=error,
                        content='Write failed' if error else 'File written',
                    )
                )
            check(user and not calls, 'partial_result')
        history.append(dict(role='user', content=user))
        return dict(
            model=MODEL,
            max_tokens=4096,
            thinking={'type': 'disabled'},
            stream=False,
            system='Complete the given synthetic order task using Write. Follow the exact receipt instruction.',
            tools=[
                dict(
                    name='Write',
                    description='Write a complete UTF-8 file, using its relative file name.',
                    input_schema=dict(
                        type='object',
                        properties=dict(
                            file_path=dict(type='string', enum=sorted(job['paths'])),
                            content=dict(type='string'),
                        ),
                        required=['file_path', 'content'],
                    ),
                )
            ],
            messages=history,
        )

    async def invoke(self, key, request):
        check(key in self.jobs and key not in self.active, 'unauthorized')
        job = self.jobs[key]
        body = self.payload(job, request)
        self.active.add(key)
        try:

            def authorized():
                check(key in self.jobs, 'revoked')
                if self.guard:
                    self.guard(job['attempt'])

            number = await self.budget.reserve(job['attempt'], authorized)
            try:
                answer = await asyncio.to_thread(self.send, body)
                self.budget.settle(number, answer.get('usage'))
            except BaseException as exc:
                self.budget.unknown(number)
                raise Refused(str(exc) if isinstance(exc, Refused) else 'usage_unknown') from None
            check(key in self.jobs and not self.budget.stopped, 'revoked')
            check(answer['stop_reason'] in ('end_turn', 'tool_use'), 'not_complete')
            for block in answer['content']:
                if block['type'] == 'text':
                    continue
                check(
                    block['type'] == 'tool_use'
                    and block['name'] == 'Write'
                    and block['input']['file_path'] in job['paths']
                    and set(block['input']) == {'file_path', 'content'}
                    and len(block['input']['content'].encode()) <= 16384,
                    'unapproved_output',
                )
            job['history'].append(dict(role='assistant', content=answer['content']))
            return answer
        finally:
            self.active.discard(key)

    async def handle(self, reader, writer):
        try:
            head = await asyncio.wait_for(reader.readuntil(b'\r\n\r\n'), 5)
            first, *lines = head.decode('latin1').split('\r\n')
            check(first.split('?')[0].split()[:2] == ['POST', '/v1/messages'], 'route')
            headers = {k.lower(): v.strip() for k, v in (line.split(':', 1) for line in lines if line)}
            key = headers.get('authorization', '').removeprefix('Bearer ')
            check(key in self.jobs, 'auth')
            size = int(headers['content-length'])
            check(0 < size < 512000, 'size')
            request = json.loads(await asyncio.wait_for(reader.readexactly(size), 5))
            answer = await self.invoke(key, request)
            if request.get('stream'):
                body = ''.join(events(answer)).encode()
                mime = 'text/event-stream'
            else:
                body = json.dumps(answer).encode()
                mime = 'application/json'
            status = '200 OK'
        except Exception as exc:
            error = str(exc) if isinstance(exc, Refused) else type(exc).__name__
            self.errors.append(error)
            self.budget.stop()
            status = '400 Bad Request'
            mime = 'application/json'
            body = b'{"type":"error","error":{"type":"invalid_request_error","message":"refused"}}'
        try:
            writer.write(
                f'HTTP/1.1 {status}\r\nContent-Type: {mime}\r\nConnection: close\r\nContent-Length: {len(body)}\r\n\r\n'.encode()
                + body
            )
            await writer.drain()
        except OSError:
            pass
        finally:
            writer.close()

    async def start(self):
        self.server = await asyncio.start_server(self.handle, '127.0.0.1', 0)
        return self.server.sockets[0].getsockname()[1]

    async def close(self):
        self.budget.stop()
        self.jobs.clear()
        self.server.close()
        await self.server.wait_closed()
        while self.active:
            await asyncio.sleep(0.05)
