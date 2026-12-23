"""014 AC-01..06. Disposable, offline Git objects. No project code is imported."""

import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from examples.orca_daily.call_rules import analyze
from examples.orca_daily.discover import Scanner
from examples.orca_daily.trial import git
from tests.discovery_cases import CASES, UNKNOWN


def sample(root, base, changes):
    repo = root / "repo"
    repo.mkdir()
    git(repo, "init", "-qb", "origin")

    def commit(path, files):
        for name, content in files.items():
            file = path / name
            file.parent.mkdir(exist_ok=True, parents=True)
            if content is None:
                file.unlink()
            else:
                file.write_text(content)
        git(path, "add", "-A")
        git(path, "commit", "--allow-empty", "-qm", "fixture")

    commit(repo, base)
    rows = []
    for name, files in changes.items():
        path = root / name
        git(repo, "worktree", "add", "-qb", "codex/" + name, str(path))
        commit(path, files)
        rows.append(
            dict(
                path=str(path),
                branch="refs/heads/codex/" + name,
                id=name,
                kind="worktree",
                projectId="demo",
                hostId="local",
            )
        )
    return dict(project="demo", host=dict(workspaces=rows, truncated=False))


def source(params, args):
    return {
        "catalog/__init__.py": "",
        "checkout/__init__.py": "",
        "catalog/rates.py": f"def quote({params}):\n    return 1\n",
        "checkout/cart.py": f"from catalog.rates import quote as q\ndef total():\n    return q({args})\n",
    }


def rule(case):
    _, p0, p1, q0, q1, *_ = case
    old = source(p0, q0)
    new = source(p1, q1)
    new["catalog/rates.py"] = new["catalog/rates.py"].replace("return 1", "return 2")
    return analyze(old, new, {"catalog/rates.py": "west", "checkout/cart.py": "east"})


class Discovery(unittest.TestCase):
    def test_frozen(self):
        for row in CASES:
            with self.subTest(name=row[0]):
                (item,) = rule(row)["rules"]
                self.assertEqual((item["matrix"], item["cause"]), row[-2:])
                self.assertEqual(item["symbol"], "catalog.rates.quote")

    def test_unknown(self):
        for case, params, args, extra in UNKNOWN:
            with self.subTest(case=case):
                a = source("x", "1")
                b = source(params, args)
                if case == "shadow":
                    b["checkout/cart.py"] = b["checkout/cart.py"].replace(
                        "    return", extra + "\n    return"
                    )
                if case == "star_import":
                    b["checkout/cart.py"] = extra + "\ndef total():\n    return quote(1)\n"
                if case == "decorated":
                    b["catalog/rates.py"] = extra + "\n" + b["catalog/rates.py"]
                result = analyze(a, b, {"catalog/rates.py": "w", "checkout/cart.py": "e"})
                self.assertTrue(result["gaps"])
                self.assertFalse(result["rules"])

    def test_git_scan_order_scope_dirty_and_cache(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp).resolve()
            base = source("x, tag=None", "1")
            base["test_cart.py"] = (
                f'from checkout.cart import total\nopen({str(root / "ran")!r},"w")\ndef test_order():\n    total()\n'
            )
            new = source("x", "1,tag=42")
            msg = sample(
                root,
                base,
                {
                    "west": {"catalog/rates.py": new["catalog/rates.py"]},
                    "east": {"checkout/cart.py": new["checkout/cart.py"]},
                },
            )
            scanner = Scanner()
            result = scanner.scan(msg)
            self.assertEqual(result["rules"][0]["cause"], "combination")
            self.assertEqual(result["tests"][0]["name"], "test_order")
            self.assertFalse((root / "ran").exists())
            msg["host"]["workspaces"].reverse()
            (root / "east/checkout/cart.py").write_text("secret_uncommitted")
            same = scanner.scan(msg)
            self.assertEqual(same["digest"], result["digest"])
            self.assertEqual(same["parsed"], 0)
            self.assertNotIn(str(root), json.dumps(result))
            self.assertNotIn("42)", json.dumps(result))
            self.assertEqual(scanner.scan(dict(msg, project="elsewhere"))["status"], "refused")
            msg["host"]["truncated"] = True
            self.assertEqual(scanner.scan(msg)["status"], "refused")

    def test_overlapping_files_and_no_change(self):
        with tempfile.TemporaryDirectory() as tmp:
            msg = sample(
                Path(tmp).resolve(), {"x.py": ""}, {"w": {"x.py": "a=1"}, "e": {"x.py": "a=2"}}
            )
            self.assertEqual(Scanner().scan(msg)["reason"], "overlap")
        with tempfile.TemporaryDirectory() as tmp:
            msg = sample(Path(tmp).resolve(), {"x.py": ""}, {"w": {}, "e": {}})
            self.assertEqual(Scanner().scan(msg)["status"], "empty")

    def test_uncertain_names_and_behavior(self):
        base = source("x", "1")
        for code in [
            "q = other\nq(1)",
            "def nested(q): return q(1)",
            "def f():\n    global q\n    q = other\nq(1)",
            'getattr(other,"q")(1)',
            "if enabled:\n    from catalog.rates import quote as q\nq(1)",
            'import catalog.rates as z\nsetattr(z,"quote",other)\nz.quote(2)',
            "broken(",
        ]:
            with self.subTest(code=code):
                new = source("x,y", "1")
                new["checkout/cart.py"] = "from catalog.rates import quote as q\n" + code
                out = analyze(base, new, {"catalog/rates.py": "x", "checkout/cart.py": "y"})
                self.assertTrue(out["gaps"])
                self.assertFalse(out["rules"])
        new = dict(base)
        new["catalog/rates.py"] = "def quote(x): return 3"
        self.assertEqual(
            analyze(base, new, {"catalog/rates.py": "x"})["behavior"], ["catalog.rates.quote"]
        )
        new["checkout/cart.py"] = (
            "from catalog.rates import quote as q\ndef t():\n    def u(): return q(3)\n"
        )
        (item,) = analyze(base, new, {"catalog/rates.py": "x", "checkout/cart.py": "y"})["rules"]
        self.assertEqual((item["scope"], item["cause"]), ("t.u", "unaligned"))

    def test_limits_and_unsafe_inputs(self):
        from examples.orca_daily.discover import LIMITS

        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp).resolve()
            msg = sample(root, source("x", "1"), {"e": {"a.py": "#" * 500}, "w": {"b.py": "a=0"}})
            for option, reason in [
                ("files", "file_limit"),
                ("total", "byte_limit"),
                ("blob", "blob_limit"),
            ]:
                with patch.dict(LIMITS, {option: 1}):
                    self.assertEqual(Scanner().scan(msg)["reason"], reason)
            (root / "w/link.py").symlink_to("b.py")
            git(root / "w", "-c", "core.fsmonitor=false", "add", "link.py")
            git(root / "w", "-c", "core.fsmonitor=false", "commit", "-qm", "link")
            git(root / "repo", "config", "diff.external", "touch " + str(root / "ran"))
            git(root / "repo", "config", "filter.trap.clean", "touch " + str(root / "ran"))
            git(root / "repo", "config", "core.fsmonitor", "touch " + str(root / "ran"))
            (root / "w/.gitattributes").write_text("*.py filter=trap")
            self.assertFalse((root / "ran").exists())
            before = sorted(root.rglob("*"))
            scanner = Scanner()
            result = scanner.scan(msg)
            self.assertIn("non_regular", [g["reason"] for g in result["gaps"]])
            self.assertEqual(before, sorted(root.rglob("*")))
            self.assertFalse((root / "ran").exists())
            rows = msg["host"]["workspaces"]
            rows[0]["id"] = rows[1]["id"]
            self.assertEqual(scanner.scan(msg)["reason"], "duplicate")
            rows[0]["id"] = "e"
            rows[0]["path"] = str(root / "w/../e")
            self.assertEqual(scanner.scan(msg)["reason"], "unsafe_path")
            rows[0]["path"] = str(root / "other")
            (root / "other").mkdir()
            git(root / "other", "init", "-qb", "codex/e")
            git(root / "other", "commit", "--allow-empty", "-qm", "other")
            rows.reverse()
            self.assertEqual(scanner.scan(msg)["reason"], "wrong_repository")

    def test_refresh_and_config(self):
        import os

        from examples.orca_daily.host import preview
        from examples.orca_daily.project import profile

        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp).resolve()
            home = root / "none"
            west = "intentlog/log.py"
            east = "intentlog/coordinator.py"
            msg = sample(
                root,
                {
                    west: "def f(x): pass",
                    east: "from intentlog.log import f\nf(1)",
                    "intentlog/__init__.py": "",
                    "tests/test_log.py": "",
                },
                {
                    "one": {west: "def f(x, y): pass"},
                    "two": {east: "from intentlog.log import f\nf(2)"},
                },
            )
            with patch.dict(os.environ, INTENT_LOG_HOME=str(home)):
                scanner = Scanner()
                first = scanner.scan(msg)
                self.assertEqual(first["counts"]["failed"], 1)
                self.assertFalse(home.exists())
                home.mkdir(mode=0o700)
                config = home / "projects.json"
                config.write_text("{")
                self.assertFalse(Scanner().scan(msg).get("pick"))
                config.write_text(json.dumps(profile("demo", root / "one", first["base"])))
                item = Scanner().scan(msg)
                self.assertEqual(item["pick"], {"A": "one", "B": "two"})
                self.assertEqual(
                    preview(home, dict(msg, pick=item["pick"]))["suite"], "projection-v1"
                )
                for count in (3, 4):
                    (root / "two" / east).write_text(f"from intentlog.log import f\nf({count},1)")
                    git(root / "two", "commit", "-qam", "advance")
                    self.assertEqual(scanner.scan(dict(msg, probe=True))["status"], "changed")
                    fresh = scanner.scan(msg)
                    self.assertEqual(fresh["parsed"], 1)
                    self.assertEqual(fresh["counts"]["failed"], 0)
                    self.assertEqual(scanner.scan(msg)["parsed"], 0)

    def test_ambiguous_base_stale_limits_and_git_only(self):
        import subprocess

        from examples.orca_daily import discover
        from examples.orca_daily.project import Rejected

        with patch.object(discover, "line", return_value="a" * 40 + "\n" + "b" * 40):
            with self.assertRaisesRegex(Rejected, "ambiguous_base"):
                discover.merge_base(".", [])
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp).resolve()
            msg = sample(
                root,
                source("x", "1"),
                {
                    "w": {"catalog/rates.py": "def quote(x,y): pass"},
                    "e": {
                        "test_shop.py": "from catalog.rates import quote\ndef test_price(): quote(3)"
                    },
                },
            )
            actual = discover.snapshot(msg)
            with patch.object(discover, "snapshot", side_effect=[actual, (None, None, None)]):
                self.assertEqual(Scanner().scan(msg)["reason"], "stale")
            original = subprocess.run

            def checked(argv, **kwargs):
                self.assertEqual(argv[0], "/usr/bin/git")
                self.assertIn(
                    argv[7],
                    ["rev-parse", "symbolic-ref", "merge-base", "diff-tree", "ls-tree", "cat-file"],
                )
                self.assertEqual(kwargs["env"]["GIT_ALLOW_PROTOCOL"], "")
                return original(argv, **kwargs)

            with patch.object(subprocess, "run", checked), patch.dict(discover.LIMITS, items=1):
                out = Scanner().scan(msg)
                self.assertTrue(out["truncated"])
                self.assertEqual(out["counts"]["failed"], 2)
                self.assertEqual(len(out["rules"]), 1)

    def test_reexport_missing_layout_and_unbound(self):
        old = source("x", "1")
        for text in [
            "from catalog.rates import quote as g\nh=g\nh(2)",
            "from catalog.rates import quote as g\nexec(blob)\ng(1)",
            'from catalog.rates import quote as g\nglobals()["g"]=other\ng(1)',
        ]:
            new = dict(old)
            new["checkout/cart.py"] = text
            out = analyze(old, new, {"checkout/cart.py": "one"})
            self.assertTrue(out["gaps"])
            self.assertFalse(out["rules"])
        old["pricing.py"] = "from catalog.rates import quote"
        old["checkout/cart.py"] = "from pricing import quote\nquote(1)"
        new = dict(old)
        new["catalog/rates.py"] = "def quote(x,y): pass"
        out = analyze(old, new, {"catalog/rates.py": "one"})
        self.assertFalse(out["rules"])
        self.assertIn("unresolved_symbol", [g["reason"] for g in out["gaps"]])
        new["catalog/rates/__init__.py"] = ""
        self.assertFalse(analyze(old, new, {"catalog/rates.py": "one"})["rules"])
