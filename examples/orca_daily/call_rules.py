"""014. Static evidence only. Never import a module from the selected project."""

import ast
import inspect
import sys
from collections import defaultdict
from hashlib import sha256
from pathlib import PurePosixPath

from .project import digest

VERSION = ("py.call.bind.v1", "py.test.related.v1", sys.version.split()[0])
FUNCTIONS = (ast.FunctionDef, ast.AsyncFunctionDef)
P = inspect.Parameter


def signature(fn):
    a = fn.args
    if fn.decorator_list or a.posonlyargs or a.vararg or a.kwarg:
        return None
    params = [(v.arg, "pos", i < len(a.args) - len(a.defaults)) for i, v in enumerate(a.args)]
    params.extend((v.arg, "kw", d is None) for v, d in zip(a.kwonlyargs, a.kw_defaults))
    return params


def binding(params, call):
    if params is None or call is None:
        return "unknown"
    sig = inspect.Signature(
        [
            P(
                name,
                P.POSITIONAL_OR_KEYWORD if kind == "pos" else P.KEYWORD_ONLY,
                default=P.empty if required else None,
            )
            for name, kind, required in params
        ]
    )
    pos, keys = call["pos"], call["keys"]
    try:
        sig.bind(*([None] * pos), **dict.fromkeys(keys))
    except TypeError:
        names = [name for name, kind, _ in params if kind == "pos"]
        if pos > len(names):
            return "too_many_positional"
        for key in keys:
            if key not in sig.parameters:
                return "unexpected_keyword:" + key
            if key in names[:pos]:
                return "duplicate_argument:" + key
        return "missing_required:" + next(
            k for k, _, required in params if required and k not in keys and k not in names[:pos]
        )
    return "ok"


def compare(old, new, before, current):
    checks = [binding(p, c) for p in (old, new) for c in (before, current)]
    bits = "".join({"ok": "1", "unknown": "?"}.get(v, "0") for v in checks)
    if "?" in bits:
        cause = "unaligned"
    elif bits[0] == "0":
        cause = "baseline"
    elif bits[1] == "0":
        cause = "needs_new" if bits[3] == "1" else "caller"
    elif bits == "1110":
        cause = "combination"
    elif bits.endswith("00"):
        cause = "provider"
    else:
        cause = "compatible"
    return dict(matrix=bits, checks=checks, cause=cause)


def children(scope):
    """Walk this lexical scope, not unrelated function bodies."""
    stack = list(reversed(scope.body))
    while stack:
        node = stack.pop()
        yield node
        if not isinstance(node, FUNCTIONS + (ast.ClassDef, ast.Lambda)):
            stack.extend(reversed(list(ast.iter_child_nodes(node))))


def index_file(raw):
    """Cache syntax summaries only. No source text, defaults or argument values."""
    result = dict(defs={}, imports={}, calls=[], gaps=[])
    defs, imports, calls, gaps = result.values()
    try:
        tree = ast.parse(raw.decode("utf-8-sig"), feature_version=(3, 9))
        # Catch invalid bindings accepted by ast.parse (e.g. repeated keyword).
        compile(tree, "<snapshot>", "exec", dont_inherit=True)
    except (ValueError, SyntaxError, UnicodeError, RecursionError, OverflowError):
        gaps.append((0, "syntax"))
        return result
    result["classes"] = {n.name for n in tree.body if isinstance(n, ast.ClassDef)}
    direct = set(tree.body)
    aliases = {}
    for node in tree.body:
        if isinstance(node, FUNCTIONS):
            defs[node.name] = dict(
                line=node.lineno,
                params=signature(node),
                defaults=digest(ast.dump(node.args)),
                code=digest(ast.dump(node, include_attributes=False)),
            )
        if isinstance(node, ast.ImportFrom) and not node.level and node.module:
            for a in node.names:
                if a.name != "*":
                    aliases[a.asname or a.name] = (node.module, a.name, node.lineno)
        elif isinstance(node, ast.Import):
            for a in node.names:
                if a.asname or "." not in a.name:
                    aliases[a.asname or a.name] = (a.name, None, node.lineno)

    def visit(scope, path, blocked):
        nodes = list(children(scope))
        local = set()
        if isinstance(scope, FUNCTIONS):
            a = scope.args
            local.update(
                v.arg for v in a.posonlyargs + a.args + a.kwonlyargs + [a.vararg, a.kwarg] if v
            )
        star = False
        seen = set()
        for node in nodes:
            if isinstance(node, ast.Name) and isinstance(node.ctx, (ast.Store, ast.Del)):
                local.add(node.id)
            if isinstance(node, ast.ExceptHandler) and node.name:
                local.add(node.name)
            if isinstance(node, FUNCTIONS + (ast.ClassDef,)):
                if node not in direct or node.name in seen or node.name in aliases:
                    local.add(node.name)
                seen.add(node.name)
            if isinstance(node, (ast.ImportFrom, ast.Import)):
                for a in node.names:
                    name = a.asname or a.name.split(".")[0]
                    if name == "*":
                        gaps.append((node.lineno, "star_import"))
                        star = True
                    elif (
                        node not in direct
                        or getattr(node, "level", 0)
                        or name not in aliases
                        or name in seen
                    ):
                        gaps.append((node.lineno, "indirect_import"))
                        local.add(name)
                    seen.add(name)
            if (
                isinstance(node, ast.Attribute)
                and isinstance(node.ctx, (ast.Store, ast.Del))
                and isinstance(node.value, ast.Name)
            ):
                local.add(node.value.id)
            if isinstance(node, ast.Lambda):
                gaps.append((node.lineno, "lambda"))
        ignored = blocked | local
        if star:
            ignored.update(aliases)
            ignored.update(defs)
        if not path:
            for k in defs.keys() & ignored:
                defs[k]["params"] = None
            imports.update({k: v for k, v in aliases.items() if k not in ignored})
        for node in nodes:
            if isinstance(node, FUNCTIONS + (ast.ClassDef,)):
                visit(node, path + [node.name], ignored)
            if not isinstance(node, ast.Call):
                continue
            f = node.func
            if isinstance(f, ast.Name):
                key = f.id
                if key in ("__import__", "getattr", "eval", "exec", "globals", "locals"):
                    gaps.append((node.lineno, "dynamic"))
                target = aliases.get(key)
                if not target or not target[1]:
                    continue
                module, name, line = target
            elif isinstance(f, ast.Attribute) and isinstance(f.value, ast.Name):
                key = f.value.id
                if f.attr == "import_module":
                    gaps.append((node.lineno, "dynamic"))
                target = aliases.get(key)
                if not target or target[1]:
                    continue
                module, _, line = target
                name = f.attr
            else:
                if isinstance(f, ast.Call):
                    gaps.append((node.lineno, "dynamic"))
                continue
            reason = None
            if key in ignored or (not path and line > node.lineno):
                reason = "shadowed"
            if any(isinstance(a, ast.Starred) for a in node.args) or any(
                k.arg is None for k in node.keywords
            ):
                reason = "expanded_arguments"
            calls.append(
                dict(
                    module=module,
                    name=name,
                    line=node.lineno,
                    col=node.col_offset,
                    scope=".".join(path),
                    pos=len(node.args),
                    keys=[k.arg for k in node.keywords],
                    imported=line,
                    reason=reason,
                    code=digest(ast.dump(node)),
                )
            )

    mutations = set()
    for node in ast.walk(tree):
        if (
            isinstance(node, ast.Call)
            and isinstance(node.func, ast.Name)
            and node.func.id in ("exec", "globals", "eval")
        ):
            mutations.update(aliases)
            mutations.update(defs)
        if (
            isinstance(node, ast.Assign)
            and isinstance(node.value, ast.Name)
            and node.value.id in aliases
        ):
            gaps.append((node.lineno, "indirect_alias"))
        if isinstance(node, ast.Global):
            mutations.update(node.names)
        if (
            isinstance(node, ast.Attribute)
            and isinstance(node.ctx, (ast.Store, ast.Del))
            and isinstance(node.value, ast.Name)
        ):
            mutations.add(node.value.id)
        if (
            isinstance(node, ast.Call)
            and isinstance(node.func, ast.Name)
            and node.func.id in ("setattr", "delattr")
            and node.args
            and isinstance(node.args[0], ast.Name)
        ):
            mutations.add(node.args[0].id)
    visit(tree, [], mutations)
    return result


def modules(files):
    found = defaultdict(list)
    for path in files:
        p = PurePosixPath(path)
        parts = p.with_suffix("").parts
        if not all(v.isidentifier() for v in parts):
            continue
        if any("/".join(parts[:i]) + "/__init__.py" not in files for i in range(1, len(parts))):
            continue
        found[".".join(parts[:-1] if parts[-1] == "__init__" else parts)].append(path)
    return {k: v[0] for k, v in found.items() if len(v) == 1}


def collect(files, gaps):
    paths = modules(files)
    definitions = {}
    calls = defaultdict(list)
    for module, path in paths.items():
        for name, item in files[path]["defs"].items():
            definitions[module + "." + name] = (path, item)
    for path, unit in files.items():
        for line, why in unit["gaps"]:
            gaps.add((path, line, why))
        for c in unit["calls"]:
            symbol = c["module"] + "." + c["name"]
            if symbol not in definitions:
                source = paths.get(c["module"])
                if source and c["name"] in files[source].get("classes", ()):
                    continue
                if (
                    c["module"] in paths
                    or c["module"].split(".")[0] in paths
                    or c["module"].replace(".", "/") + ".py" in files
                ):
                    gaps.add((path, c["line"], "unresolved_symbol"))
                continue
            if c["reason"] or definitions[symbol][1]["params"] is None:
                gaps.add((path, c["line"], c["reason"] or "unsupported_signature"))
                continue
            calls[(path, c["scope"], symbol)].append(c)
    return definitions, calls, paths


def analyze(old, new, owners, cache=None, metrics=None):
    """old/new are complete path -> bytes snapshots. owners assigns changed files only."""
    cache = {} if cache is None else cache
    used = set()
    parsed = 0

    def index(files):
        nonlocal parsed
        units, refs = {}, {}
        for name, value in sorted(files.items()):
            raw = value.encode() if isinstance(value, str) else value
            refs[name] = sha256(raw).hexdigest()
            key = (VERSION, refs[name])
            used.add(key)
            if key not in cache:
                cache[key] = index_file(raw)
                parsed += 1
            units[name] = cache[key]
        return units, refs

    first, oldrefs = index(old)
    last, refs = index(new)
    for k in set(cache) - used:
        del cache[k]
    gaps = set()
    previous, prior, _ = collect(first, set())
    current, calls, paths = collect(last, gaps)
    by_path = {v: k for k, v in paths.items()}
    for name in owners:
        if name.endswith(".py") and name not in by_path:
            gaps.add((name, 0, "module_layout"))
    changed = set()
    behavior = []
    for symbol, (file, fn) in current.items():
        if file not in owners:
            continue
        original = previous.get(symbol, (None, {}))[1]
        if fn["code"] == original.get("code"):
            continue
        if fn["params"] is None:
            gaps.add((file, fn["line"], "unsupported_signature"))
        elif fn["params"] != original.get("params") or not original:
            changed.add(symbol)
        else:
            behavior.append(symbol)
            if fn["defaults"] != original["defaults"]:
                changed.add(symbol)
    for symbol in previous.keys() - current.keys():
        gaps.add((previous[symbol][0], 0, "removed_definition"))
    rules = []
    targets = set(changed)
    for (path, scope, symbol), group in calls.items():
        file, fn = current[symbol]
        base = previous.get(symbol, (None, {}))[1]
        older = prior.get((path, scope, symbol), [])
        for c in group:
            oldcall = older[0] if len(group) == len(older) == 1 else None
            if not oldcall:
                match = [v for v in older if v["code"] == c["code"]]
                if len(match) == 1 and sum(t["code"] == c["code"] for t in group) == 1:
                    oldcall = match[0]
            if symbol not in changed and (
                path not in owners or oldcall and oldcall["code"] == c["code"]
            ):
                continue
            targets.add(symbol)
            outcome = compare(base.get("params"), fn["params"], oldcall, c)
            shape = {k: c[k] for k in ("pos", "keys")}
            previous_shape = {k: oldcall[k] for k in ("pos", "keys")} if oldcall else None
            rules.append(
                dict(
                    symbol=symbol,
                    provider=owners.get(file),
                    caller=owners.get(path),
                    definition=file,
                    defined=fn["line"],
                    path=path,
                    scope=scope,
                    line=c["line"],
                    column=c["col"] + 1,
                    shape=shape,
                    previous_shape=previous_shape,
                    imported=c["imported"],
                    old=base.get("params"),
                    new=fn["params"],
                    refs=[oldrefs.get(file), oldrefs.get(path), refs[file], refs[path]],
                    **outcome,
                )
            )
    # Only direct test calls or one edge through the enclosing top-level function.
    via = {
        by_path[r["path"]] + "." + r["scope"].split(".")[0]
        for r in rules
        if r["scope"] and r["path"] in by_path
    }
    tests = {}
    for (path, scope, symbol), group in calls.items():
        if not (symbol in targets or symbol in via):
            continue
        parts = scope.split(".")
        i = next((i for i, v in enumerate(parts) if v.startswith("test_")), None)
        if i is None:
            continue
        name = ".".join(parts[: i + 1])
        key = (path, name, symbol)
        tests[key] = dict(
            path=path,
            name=name,
            line=group[0]["line"],
            symbol=symbol,
            imported=group[0]["imported"],
            kind="direct" if symbol in targets else "caller",
        )
    changed_modules = {by_path[current[s][0]] for s in changed}
    imports = set()
    imported_modules = defaultdict(set)
    for path, unit in last.items():
        for mod, _, line in unit["imports"].values():
            imported_modules[mod].add(path)
            if mod in changed_modules:
                imports.add(path)
                if PurePosixPath(path).name.startswith("test_") and not any(
                    k[0] == path for k in tests
                ):
                    tests[(path, "", mod)] = dict(
                        path=path, name="", symbol=mod, line=line, kind="import"
                    )
    if metrics is not None:
        metrics.update(
            modules=imported_modules,
            imports=imports,
            sites=[(p, s, len(group)) for (p, _, s), group in calls.items()],
            changed=changed,
        )
    rules.sort(
        key=lambda r: (r["matrix"][-1] != "0", not r["caller"], r["path"], r["line"], r["column"])
    )
    grouped = defaultdict(list)
    for path, line, why in sorted(gaps):
        grouped[path, why].append(line)
    return dict(
        rules=rules,
        behavior=sorted(behavior),
        parsed=parsed,
        tests=sorted(tests.values(), key=lambda t: (t["kind"] == "import", t["path"], t["line"])),
        gaps=[
            dict(path=p, line=lines[0], reason=w, count=len(lines))
            for (p, w), lines in grouped.items()
        ],
    )
