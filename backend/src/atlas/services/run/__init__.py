"""Running a plan: the Executor and the parts it's built from.

    engine.py       Executor: start, advance, recover, stop, undo; the run loop
    steps.py        running nodes: steps, loops (foreach) and branches
    calls.py        calling a tool: claim, retries, time limits, undo (compensation)
    questions.py    a tool's question to the person (MCP elicitation)
    approvals.py    pausing for the person's yes
    checkpoints.py  checking results, repairing failures, rethinking the plan
    judgment.py     steps the model does itself
    finish.py       the outcome, the reply and the summary
    state.py        Run, Budget, RunContext, Pending: what's saved and resumed
    limits.py       the numbers a run stops at
    helpers.py      small pure functions the parts share
"""
