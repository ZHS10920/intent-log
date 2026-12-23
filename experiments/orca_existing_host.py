"""014 T-05e reuses the single-instance guard and CLI allowlist from 013."""

import os

from examples.orca_daily.existing import BASE, BLOBS, SUITE, config, pinned
from examples.orca_daily.project import read_files
from examples.orca_daily.trial import git
from experiments.orca_daily_host import PARENT, Pilot
from experiments.orca_existing_agents import copy_tree
from experiments.orca_gateway import check


class ExistingHost(Pilot):
    base = BASE
    suite = SUITE
    plugin_id = "intent-log-pilot-014"

    def __init__(self, lab, origin, mode):
        check(mode in ("N", "F", "F2"), "mode")
        self.origin = origin
        self.label = "il014-20261221-v05-" + mode
        self.prefix = "codex/" + self.label + "-"
        self.checkout = PARENT / self.label / "more-itertools"
        self.workspaces = {r: PARENT / (self.label + "-" + r) / "more-itertools" for r in "ABC"}
        super().__init__(lab)

    def verify_workspace(self):
        check(PARENT.resolve() == PARENT and PARENT.is_dir(), "parent")
        paths = [self.checkout, *self.paths.values()]
        if not self.checkout.exists():
            check(all(not os.path.lexists(p.parent) for p in paths), "collision")
            copy_tree(self.origin, self.checkout, self.paths, self.label)
        check(
            not git(self.checkout, "remote")
            and not (self.checkout / ".git/objects/info/alternates").exists()
            and git(self.checkout, "rev-list", "--all") == BASE,
            "not_independent",
        )
        for p in paths:
            check(
                p.resolve() == p
                and git(p, "rev-parse", "HEAD") == BASE
                and git(p, "rev-parse", "--path-format=absolute", "--git-common-dir")
                == str(self.checkout / ".git")
                and not git(p, "status", "--porcelain")
                and not any((p / k).exists() for k in (".orca", "orca.json", ".envrc", ".claude")),
                "workspace",
            )
            pinned(read_files(p, BASE, BLOBS))

    def configuration(self):
        return config(self.project, self.paths["A"])

    def authorize_tests(self, review, data):
        super().authorize_tests(review, data)
        check(review["testCount"] == 399 and set(review["modules"]) == set(BLOBS), "test_drift")
        result = self.request("verifyTests", digest=review["digest"], **data)
        check(
            result.get("verified") and result["digest"] == review["digest"] and result["edgeCount"],
            "baseline",
        )
        self.record("test_authorized", testEvidence=result["proof"], retests=result["retests"])
