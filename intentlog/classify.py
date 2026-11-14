"""Pure event-only redundancy classification (AC-09–16)."""


CLASSES = ("STALE", "SEEN_VIOLATED", "DRIFT", "UNSHARED")


def _one(events, event_type):
    matches = [event for event in events if event["type"] == event_type]
    if len(matches) != 1:
        raise ValueError("expected exactly one {} event".format(event_type))
    return matches[0]


def classify(events):
    """Return (redundant instances, summary row) for one finished run."""
    started = _one(events, "run_started")["payload"]
    judged = _one(events, "judged")["payload"]
    finished = _one(events, "run_finished")["payload"]
    commits = {event["seq"]: event for event in events if event["type"] == "committed"}
    cases = []
    for group in judged["item_groups"]:
        members = sorted(group)
        if len(members) < 2:
            continue
        first_seq = members[0]
        first = commits[first_seq]["payload"]
        for later_seq in members[1:]:
            later = commits[later_seq]["payload"]
            pair_key = "{}:{}".format(first_seq, later_seq)
            conflict = bool(judged["intent_pairs"][pair_key])
            collision = first["intent_key"] == later["intent_key"]
            visible = later["based_on_seq"] >= first_seq
            if started["variant"] == "C0":
                category = "UNSHARED"
            elif not visible:
                category = "STALE"
            elif conflict:
                category = "SEEN_VIOLATED"
            else:
                category = "DRIFT"
            cases.append({
                "first_seq": first_seq,
                "later_seq": later_seq,
                "class": category,
                "intent_conflict": conflict,
                "key_collision": collision,
            })
    counts = {name: sum(case["class"] == name for case in cases) for name in CLASSES}
    denominator = len(cases)
    row = {
        "n": started["n"],
        "k": started["k"],
        "variant": started["variant"],
        "committed": finished["committed"],
        "failed": finished["failed"],
        "redundant": denominator,
        "intent_conflict_ratio": sum(case["intent_conflict"] for case in cases) / denominator if denominator else 0.0,
        "key_collision_ratio": sum(case["key_collision"] for case in cases) / denominator if denominator else 0.0,
        "judge_model": started.get("judge_model"),
        "judge_prompt_version": started.get("judge_prompt_version"),
    }
    row.update(counts)
    return cases, row
