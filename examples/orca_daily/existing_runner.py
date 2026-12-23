"""014. Copied into the isolated read-only tree after the OS probes succeed."""

import contextlib
import importlib
import io
import json
import os
import sys
import tracemalloc
import unittest


def instrumented():
    return tracemalloc.is_tracing()


def run(ids, trace):
    root = os.path.dirname(__file__)
    sys.path.insert(0, root)
    cases = []
    results = {}
    edges = {}
    nodes = {}
    current = None
    modules = {}
    for name in ids:
        module, cls, method = name.rsplit(".", 2)
        if module not in modules:
            modules[module] = importlib.import_module(module)
        typ = vars(modules[module])[cls]
        fn = vars(typ)[method]
        if (
            typ.__module__ != module
            or not issubclass(typ, unittest.TestCase)
            or fn.__qualname__ != cls + "." + method
            or fn.__module__ != module
        ):
            raise RuntimeError
        case = typ(method)
        if case.id() != name:
            raise RuntimeError
        cases.append(case)

    codes = {}
    for module in list(sys.modules.values()):
        path = getattr(module, "__file__", None)
        if not path or not path.startswith(root + "/more_itertools/"):
            continue
        for fn in list(vars(module).values()):
            code = getattr(fn, "__code__", None)
            if code and code.co_filename == path and fn.__qualname__ == fn.__name__:
                codes[code] = path[len(root) + 1 :] + ":" + fn.__name__

    def profile(frame, event, arg):
        if event == "call" and frame.f_code in codes and current is not None:
            value = codes[frame.f_code]
            nodes[current].add(value)
            caller = codes.get(frame.f_back.f_code)
            if caller:
                edges[current].add((caller, value))

    class Result(unittest.TestResult):
        def startTest(self, test):
            nonlocal current
            super().startTest(test)
            current = test.id()
            if current in results:
                raise RuntimeError
            nodes[current] = set()
            edges[current] = set()
            results[current] = "unknown"
            if trace:
                sys.setprofile(profile)

        def stopTest(self, test):
            nonlocal current
            if trace and sys.getprofile() is not profile:
                raise RuntimeError
            sys.setprofile(None)
            current = None
            super().stopTest(test)

        def addSuccess(self, test):
            results[test.id()] = "ok"

        def addFailure(self, test, err):
            results[test.id()] = "assertion"

        def addError(self, test, err):
            name = test.id()
            if name != current:
                raise RuntimeError
            results[name] = "type" if err[0] is TypeError else "error"

    result = Result()
    unittest.TestSuite(cases).run(result)
    if (
        result.testsRun != len(ids)
        or result.skipped
        or result.expectedFailures
        or result.unexpectedSuccesses
    ):
        raise RuntimeError
    return [
        results,
        {k: sorted(v) for k, v in nodes.items() if v},
        {k: sorted(v) for k, v in edges.items() if v},
    ]


def main(ids, trace):
    tracemalloc.start(1)
    with contextlib.redirect_stdout(io.StringIO()), contextlib.redirect_stderr(io.StringIO()):
        report = run(ids, trace)
    if not instrumented():
        raise RuntimeError
    print(json.dumps(report, separators=(",", ":")))
