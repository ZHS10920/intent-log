"""013 T-04b only. A deterministic Messages stand-in for the unmodified Claude CLI."""

import json

from experiments.orca_daily_gateway import PREFIX


def respond(body):
    msgs = body["messages"]
    op = "sync"
    args = {}
    if len(msgs) > 1:
        result = json.loads(msgs[-1]["content"][0]["content"])
        op = "deliver" if result.get("basis") else None
        if op:
            basis = result["basis"]
            args = dict(basis=basis, **result["windows"])
            if basis == "A":
                for key in ("api", "test"):
                    args[key] = args[key].replace("upto_seq", "through_seq")
            elif basis == "B":
                rows = args["caller"].splitlines(True)
                args["caller"] = (
                    rows[0]
                    + """            if variant == "C1":
                projection = project_intents(log.read(run_id), upto_seq=based_on_seq)
            else:
                projection = []
"""
                    + rows[-1]
                )
            elif basis == "B2":
                args["caller"] = args["caller"].replace("upto_seq", "through_seq")
            else:
                args["budget"] += """

    def test_exact_limit(self):
        require_budget(Decimal("2"), scan_limit=Decimal("2"), run_estimates=[Decimal("2")], run_limit=Decimal("2"))
"""
    block = (
        dict(type="tool_use", name=PREFIX + op, input=args, id="toolu_" + str(len(msgs)))
        if op
        else dict(type="text", text="DONE")
    )
    return dict(
        id="msg_test_" + str(len(msgs)),
        type="message",
        role="assistant",
        model=body["model"],
        content=[block],
        stop_reason="tool_use" if op else "end_turn",
        stop_sequence=None,
        usage=dict(input_tokens=100, output_tokens=10),
    )
