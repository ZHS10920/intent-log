"""014 v0.2. Immutable test oracle and bounded unittest execution."""

import ast
import asyncio
import json
import sys
import threading
import time
from pathlib import Path

from .isolation import TreeSandbox
from .project import digest, read_files, require, sha

BASE = "41a6d0fcc01b29e6c5839979a16a834a7b4d0fd8"
API = "more_itertools/recipes.py"
CALLER = "more_itertools/more.py"
TESTS = "tests/test_recipes.py"
OTHER = "tests/test_more.py"
PATHS = {"A": [API], "B": [CALLER], "C": [TESTS]}
# Public blob identities were checked before acquiring the independent copy.
BLOBS = {
    API: "77cc2dbbf4affc424c7082e72058d5e6f16eaf70",
    CALLER: "c338ecc6211a091cbdb45246a421e256bf1505d9",
    TESTS: "a34b03ab1b1741f84ea619535bba44f718fb8c36",
    OTHER: "aa5ad1b52eea976614550ef2d83c722ec7b3179e",
    "more_itertools/__init__.py": "7921b1c48541676b9b67155075bbbf239966e335",
    "tests/__init__.py": "e69de29bb2d1d6434b8b29ae775ad8c2e48c5391",
}
RUNNER = Path(__file__).with_name("existing_runner.py")
ORACLE = "b0913521c2764a03de4d2b5bf4244133f1020389b7deda1d8a0464cb2a5bcaac"
SUITE = "existing-unittest-v1"


def pinned(files):
    import hashlib

    require(files.keys() == BLOBS.keys(), "manifest")
    for name, text in files.items():
        raw = text.encode()
        require(
            len(raw) <= 131072
            and hashlib.sha1(b"blob %d\0" % len(raw) + raw).hexdigest() == BLOBS[name],
            "blob",
        )
    require(sum(len(s.encode()) for s in files.values()) <= 1048576, "total")
    return files


def inventory(files):
    names = []
    for path, text in sorted(files.items()):
        if not path.startswith("tests/test_"):
            continue
        tree = ast.parse(text)
        for cls in tree.body:
            if not isinstance(cls, ast.ClassDef):
                continue
            for method in cls.body:
                if isinstance(method, ast.FunctionDef) and method.name.startswith("test_"):
                    require(
                        len(cls.bases) == 1
                        and ast.unparse(cls.bases[0]) in ("TestCase", "unittest.TestCase")
                        and ast.unparse(method.args) == "self",
                        "unsupported_case",
                    )
                    names.append(path[:-3].replace("/", ".") + "." + cls.name + "." + method.name)
    require(names and len(names) == len(set(names)), "duplicate_or_empty")
    return sorted(names)


def validate_result(ids, results):
    require(
        ids
        and len(set(ids)) == len(ids)
        and set(ids) == results.keys()
        and all(s in ("ok", "assertion", "type") for s in results.values()),
        "incomplete_tests",
    )
    return {k for k, v in results.items() if v != "ok"}


def authorize_repair(groups, edges, repeated):
    classify_repair(groups, edges, repeated, set())


def classify_repair(groups, edges, observed, original):
    require(len(groups) == 4, "ambiguous_failure")
    base, old, provider, combined = groups
    # A rejection can arrive before or after the provider publishes.
    require(not base and not provider and combined and observed and observed in (old, combined)
            and (old | combined) <= edges and old == original, "ambiguous_failure")
    if not old:
        return "combination_only"
    require(old == combined, "mixed_failure")
    return "own_defect"


def suite_hash():
    return digest(
        [
            sha(p.read_bytes())
            for p in (Path(__file__), RUNNER, Path(__file__).with_name("isolation.py"))
        ]
        + [sys.version, sys.executable, BLOBS, ORACLE]
    )


class Oracle:
    def __init__(self, path):
        self.base = pinned(read_files(path, BASE, BLOBS))
        self.ids = inventory(self.base)
        require(digest(self.ids) == ORACLE, "test_ids")
        self.cancel = threading.Event()
        self.sandbox = TreeSandbox(BLOBS, self.cancel)
        self.sandbox.timeout_s = 30
        self.sandbox.output_limit = 131072
        self.version = suite_hash()
        self.usage = []
        self.retests = []
        self.nodes = {}
        self.edges = {}

    def check(self, edits=None, ids=None, trace=False):
        failed = self.single(edits, ids, trace)
        if failed == {CLOCK}:
            record = {
                "candidate": digest(edits or {}),
                "trace": trace,
                "initial": CLOCK,
                "rechecks": [],
            }
            self.retests.append(record)

            def again(item):
                outcome = self.single(item, None, trace)
                record["rechecks"].append(sorted(outcome))
                return outcome

            if retest_clock(failed, edits, again):
                return set()
        return failed

    def single(self, edits=None, ids=None, trace=False):
        ids = self.ids if ids is None else ids
        require(
            self.sandbox.verified and not self.cancel.is_set() and self.version == suite_hash(),
            "isolation",
        )
        require(not trace or not edits, "trace_source")
        require(sum(u[1] for u in self.usage) < 300, "time_limit")
        started = time.monotonic()
        program = RUNNER.read_text() + "\nmain(" + repr(ids) + "," + repr(trace) + ")\n"
        result = self.sandbox.run(program, {**self.base, **(edits or {})})
        self.usage.append((len(ids), round(time.monotonic() - started, 4)))
        require(sum(u[1] for u in self.usage) <= 300, "time_limit")
        require(
            result["returncode"] == 0 and not result["reason"] and not self.cancel.is_set(),
            "runner_failed",
        )
        statuses, nodes, edges = json.loads(result["stdout"])
        failed = validate_result(ids, statuses)
        if trace:
            self.nodes = nodes
            self.edges = edges
        return failed

    def preflight(self):
        self.sandbox.selfcheck()
        require(not self.check(trace=True) and not self.check(), "baseline_failed")

    def related(self, symbols):
        return {k for k, v in self.nodes.items() if symbols.intersection(v)}

    def direct(self, provider, caller):
        return {k for k, v in self.edges.items() if [caller, provider] in v}


CLOCK = "tests.test_more.TimeLimitedTests.test_zero_limit"
WINDOWS = {"A": (API, 58, 71), "B": (CALLER, 951, 954), "C": (TESTS, 122, 121)}
PROVIDER = API + ":take"
CONSUMER = CALLER + ":spy"


def retest_clock(failed, edits, run):
    if failed != {CLOCK}:
        return False
    retries = [run(item) for _ in range(2) for item in (None, edits)]
    require(not any(retries), "unstable_clock")
    return True


def safe_fragment(role, text):
    """Only statements within the authorized function. No new imports or hooks."""
    import textwrap

    require(0 < len(text.encode()) <= 4096 and "\0" not in text, "window_size")
    try:
        tree = ast.parse(textwrap.dedent(text))
    except (SyntaxError, ValueError):
        require(False, "syntax")
    if role != "B":
        require(len(tree.body) == 1 and isinstance(tree.body[0], ast.FunctionDef), "definition")
        fn = tree.body[0]
        require(
            not fn.decorator_list
            and not fn.returns
            and not fn.args.defaults
            and ast.unparse(fn.args) == ("count, iterable" if role == "A" else "self"),
            "signature",
        )
        require(fn.name == "take" if role == "A" else fn.name.startswith("test_"), "symbol")
        tree = ast.Module(body=fn.body, type_ignores=[])
    allowed = {
        "A": {"list", "islice"},
        "B": {"take", "tee", "iter", "chain", "list", "tuple", "islice", "next"},
        "C": {"iter", "range", "next", "list", "tuple", "object"},
    }[role]
    attrs = {
        "B": {"copy"},
        "C": {"nth", "assertEqual", "assertIs", "assertTrue", "assertFalse", "assertIsNone"},
    }
    for node in ast.walk(tree):
        require(
            isinstance(
                node,
                (
                    ast.Module,
                    ast.Assign,
                    ast.Expr,
                    ast.Return,
                    ast.Call,
                    ast.Name,
                    ast.Load,
                    ast.Store,
                    ast.Tuple,
                    ast.List,
                    ast.Attribute,
                    ast.Constant,
                    ast.keyword,
                    ast.Subscript,
                    ast.Slice,
                    ast.BinOp,
                    ast.UnaryOp,
                    ast.USub,
                    ast.Add,
                    ast.Sub,
                    ast.Mult,
                    ast.If,
                    ast.IfExp,
                    ast.Compare,
                    ast.Eq,
                    ast.Is,
                    ast.NotEq,
                    ast.IsNot,
                    ast.Gt,
                    ast.GtE,
                    ast.Lt,
                    ast.LtE,
                ),
            ),
            "unsafe_statement",
        )
        if isinstance(node, ast.Attribute):
            require(
                isinstance(node.ctx, ast.Load) and node.attr in attrs.get(role, set()), "attribute"
            )
        if isinstance(node, ast.Name):
            require(not node.id.startswith("__"), "name")
        if isinstance(node, ast.Subscript):
            require(isinstance(node.ctx, ast.Load), "mutation")
        if isinstance(node, ast.Call):
            require(
                isinstance(node.func, ast.Attribute)
                or isinstance(node.func, ast.Name)
                and node.func.id in allowed,
                "call",
            )
    return text


def replace(base, role, fragment):
    path, lo, hi = WINDOWS[role]
    lines = base[path].splitlines(True)
    return "".join(lines[: lo - 1]) + fragment + "".join(lines[hi:])


def window(base, role, source):
    name, lo, hi = WINDOWS[role]
    lines = base[name].splitlines(True)
    left, right = "".join(lines[: lo - 1]), "".join(lines[hi:])
    require(
        source.startswith(left) and source.endswith(right) and len(source.encode()) <= 131072,
        "outside_scope",
    )
    fragment = source[len(left) : len(source) - len(right)]
    safe_fragment(role, fragment)
    ast.parse(source)
    if role in ("B", "C"):
        require(
            all(not s.strip() or s.startswith("    ") for s in fragment.splitlines()),
            "method_scope",
        )
    return fragment


def interface(source):
    fn = next(
        n for n in ast.parse(source).body if isinstance(n, ast.FunctionDef) and n.name == "take"
    )
    params = ast.unparse(fn.args)
    require(params in ("n, iterable", "count, iterable"), "unknown_api")
    return "take(" + params + ")"


def config(project, path):
    from .project import common

    return dict(
        project=project,
        base=BASE,
        common=common(path),
        paths=PATHS,
        suite=SUITE,
        suite_hash=suite_hash(),
        expose="take.signature",
        fingerprint="provider.blob",
        routes={},
        depends={"B": "A"},
        windows=WINDOWS_AS_DATA,
    )


WINDOWS_AS_DATA = {k: list(v) for k, v in WINDOWS.items()}


class ExistingSuite(Oracle):
    def __init__(self, plan):
        super().__init__(plan["roles"]["A"]["path"])
        require(self.version == plan["suite_hash"], "suite_changed")
        self.lock = asyncio.Lock()
        self.routes = set()

    def preflight(self):
        super().preflight()
        self.routes = self.direct(PROVIDER, CONSUMER)
        require(
            self.routes and self.related({API + ":nth"}).isdisjoint(self.routes), "missing_edge"
        )

    def evidence(self):
        return digest([self.version, self.ids, sorted(self.routes)])

    def verify_candidate(self, role, files):
        for name, source in files.items():
            owner = next(k for k, v in PATHS.items() if name in v)
            require(role in ("all", owner) or role == "B" and owner == "A", "scope")
            if source != self.base[name]:
                window(self.base, owner, source)
        if role in ("A", "all"):
            require(interface(files[API]) == "take(count, iterable)", "missing_migration")

    def evaluate(self, role, files):
        self.verify_candidate(role, files)
        original = {k: v for k, v in files.items() if k != TESTS}
        failures = set()
        if role != "C":
            failures = self.check(original)
        if role in ("C", "all"):
            augmented = {**self.base, **files}
            ids = inventory(augmented)
            extra = set(ids) - set(self.ids)
            require(
                len(extra) == 1
                and set(self.ids) < set(ids)
                and next(iter(extra)).startswith("tests.test_recipes.NthTests."),
                "new_test",
            )
            failures |= self.check(files, sorted(extra | self.related({API + ":nth"})))
            if role == "C" and not failures:
                mutant = self.base[API].replace(
                    "return next(islice(iterable, n, None), default)",
                    "answer = next(islice(iterable, n, None), default)\n    next(iterable, None)\n    return answer",
                )
                require(
                    mutant != self.base[API]
                    and self.check({**files, API: mutant}, sorted(extra)) == extra,
                    "weak_test",
                )
        return sorted(failures)

    async def validate(self, role, files):
        async with self.lock:
            return await asyncio.to_thread(self.evaluate, role, files)

    async def prove(self, files, failed, original=()):
        async with self.lock:

            def confirm():
                combinations = [{}, {CALLER: files[CALLER]}, {API: files[API]}, files]
                groups = [self.check(items) for items in combinations]
                reason = classify_repair(groups, self.routes, set(failed), set(original))
                if reason == "own_defect":
                    require(self.check(files) == groups[3], "unstable_defect")
                return reason

            return await asyncio.to_thread(confirm)
