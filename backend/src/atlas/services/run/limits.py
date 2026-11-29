"""How far a run may go: the numbers the executor stops at."""
from __future__ import annotations

DONE_STATES = {"done", "skipped"}
MAX_PATCH_NODES = 8
MAX_ANSWER_CHARS = 24_000      # results the final answer reads; the latest steps come first
MAX_AUDIT_CHARS = 8_000
UNSURE = "it may already have happened, so check before running it again"
# Loops are what's limited, not attempts: the model may keep rethinking (retry, new tools, new steps, a whole new plan)
# as long as it's getting somewhere. It's refused when it repeats itself (the same decision, call or plan shape), and a
# step that has had MAX_STALLED rethinks in a row without getting anywhere (nothing it waits on got done in between) is
# dropped, with a warning on the last try, while the rest of the run carries on. The run's budget of model and tool
# calls, and MAX_RESHAPES changes to the plan, are the backstops.
MAX_STALLED = 4
MAX_RESHAPES = 8
MAX_CHECKS_PER_STEP = 5        # rethinks about one step, whatever else happens (an answer from the user counts as one)
RESERVED_FOR_ANSWER = 1        # model calls kept back so a run can always say what happened
MAX_UNASKED_ITEMS = 3          # a step that changes more things than this at once shows them all first
REWRITTEN = "Atlas changed this step after reading earlier results"
MAX_LOOKUPS = 2                # read-only tool calls one reasoning step may make before it has to decide
RERUN = "rerun"                 # a rethink of one loop branch rewrote its step: the branch runs it again
GONE = "gone"                  # an edit removed this step while it waited for its turn
MAX_STALE = 20                 # restarts of a step whose definition changed under it (each took a plan change)
MAX_LOOP_RETHINKS = 10         # decisions one loop step may cost: a third of the run's model calls, whatever its size
HELD = "held"                  # a loop item that didn't start because another item failed first
RETHINK = "rethink"            # a loop item failed: it's decided once the round's other items are finished
REACH = 6                      # tools from the whole registry a new plan may also use (anything new is asked first)
BIG_WINDOW = 40_000            # characters a model must be able to read before a reasoning step is shown the tools
CONTROL = {"next", "skip", "reason", "question", "options", "result"}   # a judgment's decision, not its data
ELICIT_WAIT_S = 120.0          # a tool's question is held open this long for the answer (see services/elicit.py)
ELICIT_MAX_REPLAYS = 20        # saved answers one step is given in this process: more is a server asking in a loop
