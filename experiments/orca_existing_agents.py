"""014 T-05. Isolated source windows, real Claude CLI and proof of in-session repair."""

import ast
import asyncio
import json
import textwrap

from examples.orca_daily.existing import (
    API,
    BASE,
    BLOBS,
    CALLER,
    OTHER,
    TESTS,
    WINDOWS,
    config,
    inventory,
    pinned,
    safe_fragment,
    window,
)
from examples.orca_daily.project import Rejected, digest, read_files, require, sha
from examples.orca_daily.trial import git
from experiments.orca_daily_live import Offline, Round
from experiments.orca_daily_tools import Adapter, Windows
from experiments.orca_gateway import MODEL, Budget, Refused, check

PARTS = {
    "A": [
        (API, 58, 71, "433c9d6d8f66b736b084371b7d9ef617e4af4a22449d39b360d7941b3a8e5102"),
        (TESTS, 16, 39, "b710404089d444b948d0c472e179ae4678201f023d212675265f811baf776687"),
    ],
    "B": [
        (CALLER, 914, 954, "f3e7de11b603be45102474fc28559cd2d87e16aba79baac068e52dc12da4413e"),
        (OTHER, 903, 943, "79a39faa1404f14c4cca5f176fe8c4c6549994fc378b6c5e094f1f5ead4314a3"),
    ],
    "C": [
        (API, 143, 153, "cfb926b36f54503ccadc1f953d88436caa796a26aac5df4be75a4711ea9a5c69"),
        (TESTS, 105, 121, "0cc0d417d7d5ec5706e629fac1555a19e23c0dcd9cccace129afcb1f124632f2"),
    ],
}
TASK = {
    "A": "Migrate the public take keyword n to count, including its description. Preserve behavior and positional order. Replace only the full take function with its docstring. Do not include the read-only tests.",
    "B": "Optimize spy by using two independent outputs of tee to avoid copying the head. Preserve behavior including head mutation. tee, chain, take are imported. Replace ONLY the four-space indented statements after the docstring, no function header or docstring. Use take with the issued signature.",
    "C": "Append ONLY one new four-space indented test_consumption method in NthTests. Make an iterator of range(6), check mi.nth at index 2 returns 2, then check next on the same iterator returns 3. Use self.assertEqual. No changes to existing methods.",
}


def material(base, role):
    pinned(base)
    result = []
    for path, lo, hi, h in PARTS[role]:
        value = "".join(base[path].splitlines(True)[lo - 1 : hi])
        require(sha(value.encode()) == h, "window_drift")
        result.append(value)
    return result


REASONS = {
    "window_size", "syntax", "definition", "signature", "symbol", "unsafe_statement",
    "attribute", "name", "mutation", "call", "outside_scope", "method_scope",
    "unsupported_case", "duplicate_or_empty", "case_count",
}
SHAPE = {
    "A": "Only def take(count, iterable) at column zero, with docstring and body.",
    "B": "Only the body statements, starting with four spaces. No def or docstring.",
    "C": "Only def test_consumption(self) with four leading spaces and eight for its body. No class or existing methods.",
}


class PatchRejected(Refused):
    """Only raised by validation before any write."""


def definition_shape(workspace, patch):
    """Classify a rejected, parseable patch. Never submit or execute a rewrite."""
    nodes = ast.parse(textwrap.dedent(patch)).body
    if not nodes:
        return "empty"
    if sum(isinstance(n, (ast.ClassDef, ast.FunctionDef)) for n in nodes) > 1:
        return "multiple_definitions"
    if workspace.role != "C":
        return "other_structure"
    first = nodes[0]
    if len(nodes) == 1 and isinstance(first, ast.ClassDef):
        if first.name != "NthTests":
            return "other_class"
        if first.decorator_list or first.keywords or [ast.unparse(b) for b in first.bases] not in (
            [], ["TestCase"], ["unittest.TestCase"]
        ):
            return "other_structure"
        if patch.strip().startswith(workspace.context[1]):
            probe = patch.strip()[len(workspace.context[1]):]
        else:
            methods = first.body[1:] if ast.get_docstring(first) is not None else first.body
            if len(methods) != 1 or not isinstance(methods[0], ast.FunctionDef):
                return "multiple_definitions" if len(methods) > 1 else "other_structure"
            probe = ast.unparse(methods[0])
        shape = "class_wrapper"
    elif all(isinstance(n, (ast.Assign, ast.Expr)) for n in nodes):
        probe = "def test_consumption(self):\n" + textwrap.indent(textwrap.dedent(patch), "    ")
        shape = "body_only"
    else:
        return "other_structure"
    try:
        safe_fragment("C", probe)
    except Rejected:
        return "unsafe_or_invalid"
    return shape


class Fragments(Windows):
    label = "014"

    def __init__(self, path, role):
        self.path, self.role = path, role
        self.branch = git(path, "symbolic-ref", "--short", "HEAD")
        self.head = BASE
        self.commits = {}
        self.base = read_files(path, BASE, BLOBS)
        self.context = material(self.base, role)
        self.allowed = set(inventory(self.base))
        name, lo, hi = WINDOWS[role]
        lines = self.base[name].splitlines(True)
        self.edges = {"patch": (name, "".join(lines[: lo - 1]), "".join(lines[hi:]))}
        self.fragments = {"patch": "".join(lines[lo - 1 : hi])}
        self.verify()

    def commit(self, attempt, replacements):
        check(set(replacements) == {"patch"}, "patch_only")
        name, left, right = self.edges["patch"]
        new = replacements["patch"].rstrip() + "\n"
        if self.role == "C":
            new = "\n" + new
        candidate = left + new + right
        try:
            window(self.base, self.role, candidate)
            if self.role == "C":
                require(len(inventory({**self.base, name: candidate})) == 400, "case_count")
        except Rejected as exc:
            raise PatchRejected(str(exc) if str(exc) in REASONS else "unknown") from None
        except (SyntaxError, ValueError):
            raise PatchRejected("syntax") from None
        return super().commit(attempt, {"patch": new})


class ExistingAdapter(Adapter):
    fields = ("patch",)
    wait_probe = False

    def __init__(self, *args):
        super().__init__(*args)
        self.corrected = False
        self.task = TASK[self.role] + " " + SHAPE[self.role] + (
            " On format_error call deliver once more with the same basis and corrected patch."
        )
        if self.role == "B":
            self.task += (
                " On repair use the issued interface. own_defect means your change failed "
                "the same tests on both interfaces. Fix the behavior. combination_only "
                "means only the new combination failed. Update the caller for that interface."
            )
            if self.gate.mode in ("E", "F"):
                self.task += " Pass both take arguments explicitly by keyword, matching the issued signature."

    async def call(self, name, args):
        # Orca returns a run id before the coordinator creates the log. Wait
        # inside A's bound delivery so startup races cannot silently lose the gate.
        if self.role == "A" and name == "deliver" and self.gate.mode == "F":
            while not self.gate.release.is_set():
                self.guard()
                if any(
                    row["type"] in ("bundle_published", "bundle_rejected")
                    and row["payload"]["owner"] == "B" for row in self.rows()
                ):
                    self.gate.release.set()
                    break
                await asyncio.sleep(0.1)
        if self.role == "B" and self.attempt == "B" and name == "deliver" and self.gate.mode == "E":
            self.gate.release.set()
            while not any(r["type"] == "upstream_published" for r in self.rows()):
                self.guard()
                await asyncio.sleep(0.1)
        try:
            return await super().call(name, args)
        except PatchRejected as exc:
            reason = str(exc)
            shape = definition_shape(self.w, args["patch"]) if reason == "definition" else reason
            retry = not self.corrected and shape in (
                "syntax", "method_scope", "class_wrapper", "body_only"
            )
            self.record("patch_rejected", role=self.role, attempt=self.attempt,
                        reason=reason, shape=shape, retry=retry)
            if not retry:
                raise
            self.guard()
            self.w.verify()
            self.corrected = True
            value = dict(status="format_error", basis=self.attempt, reason=reason,
                         hint=SHAPE[self.role] + " Valid Python only, no markdown.", remaining=0)
            self.record("tool_result", role=self.role, attempt=self.attempt,
                        status=value["status"], material=digest(value))
            return value

    def response(self, result, name, stage):
        status = result["status"]
        allowed = {
            "A": ["published", "complete"],
            "C": ["passed", "complete"],
            "B": ["repair", "complete"],
            "B2": ["complete"],
        }
        check(status in (["ready"] if name == "sync" else allowed[stage]), "unexpected_status")
        data = dict(status=status)
        if status not in ("ready", "repair"):
            self.done = True
            return data
        if status == "repair":
            tests = result["failed_checks"]
            check(
                stage == "B"
                and result["commit"] == self.w.head
                and result["remaining"] == 0
                and result.get("reason") in ("own_defect", "combination_only")
                and tests
                and set(tests) <= self.w.allowed,
                "invalid_ticket",
            )
            self.attempt = "B2"
            data.update(
                failed=tests,
                reason=result["reason"],
                remaining=0,
                location="more_itertools/more.py:spy",
                previous=self.w.fragments["patch"],
            )
        check(result["attempt"] == self.attempt and result["owner"] == self.role, "wrong_owner")
        self.basis = result["basis"]
        data.update(basis=self.attempt, source=self.w.context)
        if self.role == "B":
            check(result["interface"] in ("take(n, iterable)", "take(count, iterable)"), "api")
            data.update(interface=result["interface"])
        return data


def outcome(rows, audit):
    def events(seq, t):
        return [r["payload"] for r in seq if r["type"] == t]

    end = events(rows, "run_finished")
    check(
        len(end) == 1 and end[0]["status"] == "complete" and rows[-1]["type"] == "run_finished",
        "incomplete",
    )
    repairs = events(rows, "repair_started")
    combinations = events(rows, "combination_verified")
    defects = events(rows, "defect_verified")
    proofs = combinations + defects
    kind = "own_defect" if defects else "combination_only" if combinations else None
    claimed = events(rows, "repair_claimed")
    check(
        len(repairs) == len(proofs) == len(claimed) <= 1
        and all(r["owner"] == "B" for r in repairs + claimed),
        "repair_count",
    )
    if proofs:
        check(proofs[0]["matrix"] == ("1010" if defects else "1110") and proofs[0]["tests"]
              and repairs[0].get("reason", "combination_only") == kind
              and repairs[0]["remaining_after_dispatch"] == 0, "evidence")
    check(len(events(rows, "delivery_received")) == 3 + len(repairs), "deliveries")
    checks = events(rows, "integration_checked")
    check(len(checks) == 1 and not checks[0]["failed_checks"], "final_tests")
    for role in "ABC":
        group = [r for r in audit if r["payload"].get("role") == role]
        check(len(events(group, "started")) == len(events(group, "verified")) == 1, "identity")
        sent = events(group, "tool_result")
        ack = events(group, "cli_received")
        rejected = events(group, "patch_rejected")
        feedback = [r for r in sent if r["status"] == "format_error"]
        check(
            len(rejected) == len(feedback) <= 1
            and all(r["retry"] for r in rejected)
            and len(sent) == 2 + int(role == "B" and bool(repairs)) + len(feedback)
            and [r["material"] for r in ack] == [r["material"] for r in sent],
            "receipt",
        )
    return kind


class ExistingBudget(Budget):
    """Only the non-thinking Flash request has this smaller output bound."""

    output_limit = 4096
    reservation = 2 * 1_048_576 + 8 * output_limit

    async def reserve(self, attempt, guard=None, *, body=None):
        check(
            isinstance(body, dict)
            and body.get("model") == MODEL
            and body.get("thinking") == {"type": "disabled"}
            and body.get("max_tokens") == self.output_limit,
            "unbounded_request",
        )
        return await super().reserve(attempt, guard)


class ExistingRound(Round):
    budget_type = ExistingBudget
    windows_type = Fragments
    adapter_type = ExistingAdapter

    def __init__(self, *args, mode, **kwargs):
        super().__init__(*args, **kwargs)
        self.ledger = "pilot-" + mode
        self.gate.mode = mode
        if mode in ("N", "S"):
            self.gate.release.set()

    def verify_outcome(self, rows, audit):
        self.repaired = outcome(rows, audit)
        if not self.real:
            expected = {"N": [], "S": [], "E": ["method_scope"], "F": ["class_wrapper"]}
            shapes = [r["payload"]["shape"] for r in audit
                      if r["type"] == "patch_rejected" and r["payload"]["role"] == "C"]
            check(shapes == expected[self.gate.mode], "format_probe")
        self.record("validated", repaired=bool(self.repaired), repair_kind=self.repaired)


def copy_tree(origin, project, paths, label):
    project.mkdir(parents=True)
    git(project, "init", "-qb", "codex/" + label + "-snapshot")
    git(project, "fetch", "--quiet", "--no-tags", "--depth=1", str(origin), BASE)
    git(project, "switch", "-qc", "codex/" + label + "-base", BASE)
    pinned(read_files(project, BASE, BLOBS))
    for role, path in paths.items():
        path.parent.mkdir(exist_ok=True, parents=True)
        git(project, "worktree", "add", "-qb", "codex/" + label + "-" + role, str(path), BASE)


class Local(Offline):
    def __init__(self, root, origin):
        super().__init__(root)
        self.origin = origin

    def setup(self):
        paths = {r: self.root / r for r in "ABC"}
        copy_tree(self.origin, self.root / "repo", paths, "il014")
        host = dict(
            truncated=False,
            workspaces=[
                dict(
                    id=r,
                    path=str(p),
                    branch="codex/il014-" + r,
                    kind="worktree",
                    hostId="local",
                    projectId="demo",
                )
                for r, p in paths.items()
            ],
        )
        return host, config("demo", paths["A"])


def mock(mode, base):
    from .orca_daily_gateway import PREFIX
    from .orca_existing_compare import candidates

    pieces = candidates(base)
    if mode in ("E", "F"):
        pieces["B"] = pieces["F"]
    if mode == "S":
        pieces["B2"] = pieces["B"]
        pieces["B"] = "    p, q = tee(iterable)\n    head = take(n, q)\n    return head, chain(head, p)\n"

    def respond(body):
        history = body["messages"]
        args = {}
        op = "sync"
        if len(history) > 1:
            result = json.loads(history[-1]["content"][0]["content"])
            basis = result.get("basis")
            if basis:
                if basis == "B2":
                    check(result["reason"] == ("own_defect" if mode == "S" else "combination_only"),
                          "wrong_reason")
                op = "deliver"
                args = dict(basis=basis, patch=pieces[basis])
                if mode == "E" and basis == "C" and result["status"] == "ready":
                    args["patch"] = textwrap.dedent(args["patch"])
                if mode == "F" and basis == "C" and result["status"] == "ready":
                    args["patch"] = 'class NthTests(TestCase):\n    """group"""' + args["patch"]
            else:
                op = None
        block = (
            dict(type="tool_use", name=PREFIX + op, id="toolu_" + str(len(history)), input=args)
            if op
            else dict(type="text", text="DONE")
        )
        return dict(
            id="msg_test_" + str(len(history)),
            type="message",
            role="assistant",
            model=body["model"],
            content=[block],
            stop_reason="tool_use" if op else "end_turn",
            stop_sequence=None,
            usage=dict(input_tokens=100, output_tokens=10),
        )

    return respond
