"""013 AC-08b/f. One private HTTP listener per CLI. No raw request logging."""

import asyncio
import json
import secrets

from examples.orca_daily.project import digest
from experiments.orca_daily_tools import PARTS
from experiments.orca_gateway import MODEL, Refused, check, events

TASKS = {
    "A": "Rename the public keyword upto_seq to through_seq in project_intents and update its test. Preserve inclusive bounds, default behavior, and all assertions. The api window starts with def at column 0, the test window with 4 spaces before def. Use exactly the same code except for renaming the keyword throughout both windows.",
    "B": 'Refactor the projection assignment into an explicit if variant == "C1" / else block, keeping the 12 spaces of leading indentation for based_on_seq, if, else, and worker_input, preserving the surrounding statements, named keyword argument per the supplied interface, historical offset and C0 empty list. If repair is returned, update your submitted window for the new interface and deliver it again.',
    "C": "Keep the original line exactly, including the 8 leading spaces. After it append a blank line and a separate 4-space indented unittest method def test_exact_limit(self): calling require_budget with both estimates exactly at their respective limits. Decimal and require_budget are imported. It should not raise.",
}
PREFIX = "mcp__intent__"
SYSTEM = (
    "Call sync first. Then call deliver with the basis and complete replacement strings for each named Python window. "
    "Preserve indentation, surrounding lines in the windows and final newlines. No markdown. "
    "Use exactly one tool call per turn. On repair deliver again with the new basis. "
    "After published, passed or complete, reply only DONE."
)


def schema(role,fields_for_role=None):
    fields = {"basis": dict(type="string")}
    for k in fields_for_role or [item[0] for item in PARTS[role]]:
        fields[k] = dict(type="string")
    return [
        dict(
            name=name,
            description=desc,
            inputSchema=dict(
                type="object", properties=props, required=list(props), additionalProperties=False
            ),
        )
        for name, desc, props in [
            ("sync", "Get assigned source windows and basis.", {}),
            ("deliver", "Submit complete replacement windows and wait for result.", fields),
        ]
    ]


class Peer:
    drain_seconds = 15

    def __init__(self, role, budget, send, adapter, record):
        self.role, self.budget, self.send, self.adapter, self.record = (
            role,
            budget,
            send,
            adapter,
            record,
        )
        self.task = getattr(adapter,'task',TASKS[role])
        self.tools = schema(role,getattr(adapter,'fields',None))
        self.key = secrets.token_hex(32)
        self.mcp = secrets.token_hex(32)
        self.names = [PREFIX + t["name"] for t in self.tools]
        self.history = []
        self.pending = None
        self.result = None
        self.final = False
        self.busy = False
        self.open_calls = set()
        self.metering = None
        self.ready = asyncio.Event()
        self.errors = []

    def guard(self):
        check(not self.budget.stopped, "revoked")
        if self.adapter:
            self.adapter.guard()

    def validate(self, name, args):
        if name == "sync":
            check(args == {} and not self.adapter.basis, "sync")
        else:
            check(
                name == "deliver"
                and self.adapter
                and self.adapter.basis
                and args.get("basis") == self.adapter.attempt
                and set(args) == {"basis", *self.adapter.w.fragments}
                and all(isinstance(x, str) and 0 < len(x.encode()) <= 8192 for x in args.values()),
                "invalid_delivery",
            )

    def payload(self, request):
        self.guard()
        check(not self.final and request.get("model") == MODEL, "model")
        names = {x["name"] for x in request.get("tools", [])}
        check(set(self.names) <= names, "tools_unavailable")
        last = [m for m in request["messages"] if m["role"] != "system"][-1]
        check(last["role"] == "user", "missing_user")
        if not self.history:
            check(self.task in str(last["content"]), "wrong_task")
            content = self.task
        else:
            check(self.pending and self.result is not None, "unconfirmed_result")
            results = [
                x
                for x in last["content"]
                if isinstance(x, dict)
                and x.get("type") == "tool_result"
                and x.get("tool_use_id") == self.pending["id"]
            ]
            check(len(results) == 1, "receipt_count")
            check(not results[0].get("is_error"), "receipt_error")
            data = json.dumps(self.result, separators=(",", ":"))
            received = results[0]["content"]
            if isinstance(received, list):
                received = "".join(x.get("text", "") for x in received)
            check(data in received, "receipt_mismatch")
            content = [dict(type="tool_result", tool_use_id=self.pending["id"], content=data)]
            self.record(
                "cli_received",
                role=self.role,
                material=digest(self.result),
                status=self.result["status"],
            )
            self.pending = self.result = None
        self.history.append(dict(role="user", content=content))
        return dict(
            model=MODEL,
            max_tokens=4096,
            thinking={"type": "disabled"},
            stream=False,
            system=SYSTEM,
            tools=[
                dict(
                    name=PREFIX + t["name"],
                    description=t["description"],
                    input_schema=t["inputSchema"],
                )
                for t in self.tools
            ],
            messages=list(self.history),
        )

    async def messages(self, request):
        check(not self.busy, "parallel")
        self.busy = True
        try:
            body = self.payload(request)
            while not self.ready.is_set():
                self.guard()
                await asyncio.sleep(0.05)
            self.guard()
            number = await self.budget.reserve(self.role, self.guard, body=body)
            self.metering = asyncio.current_task()
            try:
                self.record("outbound", role=self.role, number=number, body=digest(body))
                answer = await asyncio.wait_for(asyncio.to_thread(self.send, body), 80)
                self.budget.settle(number, answer.get("usage"))
            except BaseException:
                self.budget.unknown(number)
                raise
            finally:
                self.metering = None
            if self.budget.stopped:
                self.record("settled_after_stop", role=self.role, number=number)
            self.guard()
            check(answer["model"].lower() in (MODEL, "deepseek-v4.1-flash-1214"), "response_model")
            self.record("response", role=self.role, number=number, model=answer["model"])
            blocks = answer["content"]
            calls = [b for b in blocks if b["type"] != "text"]
            if self.adapter.done:
                check(
                    answer["stop_reason"] == "end_turn"
                    and not calls
                    and "".join(b["text"] for b in blocks).strip() == "DONE",
                    "completion",
                )
                self.final = True
            else:
                check(
                    answer["stop_reason"] == "tool_use"
                    and len(calls) == 1
                    and calls[0]["type"] == "tool_use"
                    and calls[0]["name"] in self.names,
                    "call_expected",
                )
                call = calls[0]
                self.validate(call["name"][len(PREFIX) :], call["input"])
                self.pending = call
                self.record(
                    "model_call", role=self.role, call=digest(call), attempt=self.adapter.attempt
                )
            self.history.append(dict(role="assistant", content=blocks))
            return answer
        finally:
            self.busy = False

    async def rpc(self, req):
        self.guard()
        method = req["method"]
        params = req.get("params", {})
        if method == "initialize":
            return dict(
                protocolVersion=params["protocolVersion"],
                capabilities={"tools": {}},
                serverInfo=dict(name="intent", version="1"),
            )
        if method in ("resources/list", "resources/templates/list", "prompts/list", "skills/list"):
            return {
                method.split("/")[0]
                if method != "resources/templates/list"
                else "resourceTemplates": []
            }
        if method == "tools/list":
            return dict(tools=self.tools)
        if method in ("ping", "notifications/initialized"):
            return {}
        if method != "tools/call":
            return None
        check(self.pending and not self.busy, "unsolicited_call")
        args = params.get("arguments", {})
        name = params["name"]
        check(
            PREFIX + name == self.pending["name"] and args == self.pending["input"],
            "unmatched_call",
        )
        self.busy = True
        try:
            self.result = await asyncio.wait_for(self.adapter.call(name, args), 180)
            return dict(
                content=[dict(type="text", text=json.dumps(self.result, separators=(",", ":")))]
            )
        finally:
            self.busy = False

    async def handle(self, reader, writer):
        task = asyncio.current_task()
        self.open_calls.add(task)
        code = "200 OK"
        mime = "application/json"
        try:
            first, *lines = (
                (await asyncio.wait_for(reader.readuntil(b"\r\n\r\n"), 5))
                .decode("latin1")
                .splitlines()
            )
            method, path, _ = first.split()
            headers = {
                k.lower(): v.strip() for k, v in (line.split(":", 1) for line in lines if line)
            }
            auth = headers.get("authorization", "")
            check("origin" not in headers, "origin")
            if method in ("GET", "DELETE") and path == "/mcp":
                code, body = "405 Method Not Allowed", b""
            else:
                size = int(headers.get("content-length", "0"))
                check(method == "POST" and 0 < size <= 512000, "bad_request")
                request = json.loads(await asyncio.wait_for(reader.readexactly(size), 5))
                if path == "/mcp" and auth == "Bearer " + self.mcp:
                    result = await self.rpc(request)
                    body = json.dumps(
                        dict(jsonrpc="2.0", id=request.get("id"), result=result)
                    ).encode()
                    if result is None:
                        body = json.dumps(
                            dict(
                                jsonrpc="2.0",
                                id=request.get("id"),
                                error=dict(code=-32601, message="Method not found"),
                            )
                        ).encode()
                    if "id" not in request:
                        code, body = "202 Accepted", b""
                else:
                    check(
                        path.split("?")[0] == "/v1/messages" and auth == "Bearer " + self.key,
                        "route",
                    )
                    answer = await self.messages(request)
                    if request.get("stream"):
                        mime = "text/event-stream"
                        body = "".join(events(answer)).encode()
                    else:
                        body = json.dumps(answer).encode()
        except asyncio.CancelledError:
            writer.close()
            self.open_calls.discard(task)
            raise
        except Exception as e:
            reason = str(e) if isinstance(e, Refused) else type(e).__name__
            self.errors.append(reason)
            self.record("refused", role=self.role, reason=reason)
            self.budget.stop()
            code, body = "400 Bad Request", b"{}"
        try:
            writer.write(
                f"HTTP/1.1 {code}\r\nContent-Type: {mime}\r\nConnection: close\r\nContent-Length: {len(body)}\r\n\r\n".encode()
                + body
            )
            await writer.drain()
        except OSError:
            pass
        finally:
            writer.close()
            self.open_calls.discard(task)

    async def start(self):
        self.server = await asyncio.start_server(self.handle, "127.0.0.1", 0)
        return self.server.sockets[0].getsockname()[1]

    async def close(self):
        self.budget.stop()
        self.server.close()
        await self.server.wait_closed()
        # A stopped peer may collect usage, but guard() prevents delivery of its answer.
        calls = set(self.open_calls)
        inflight = self.metering
        for task in calls:
            if task is not inflight:
                task.cancel()
        if inflight is not None:
            calls.add(inflight)
            _, pending = await asyncio.wait([inflight], timeout=self.drain_seconds)
            if pending:
                inflight.cancel()
        await asyncio.gather(*calls, return_exceptions=True)
