# The executor: services/run

Running a plan, one file per part. Generated from the code by `docs/code-map/build.py`: edit the code's docstrings, or `docs/code-map/guide.json`, not this page.

[All reference pages](README.md) · [Code map](../code-map/index.html)

## atlas/services/run/

The executor, one file per part. engine.py holds the Executor class; the other files are mixins it's built from (steps, calls, questions, approvals, checkpoints, judgment, finish). state.py is what's saved between pauses.

| File | What it's for |
|---|---|
| [__init__.py](#atlas-services-run) | Running a plan: the Executor and the parts it's built from. |
| [approvals.py](#atlas-services-run-approvals) | Pausing for the person's yes: what needs approval, what an approval shows, and approving or rejecting. |
| [calls.py](#atlas-services-run-calls) | Calling one tool: claiming the call so it never runs twice, retries, time limits, and undoing calls (saga compensation). |
| [checkpoints.py](#atlas-services-run-checkpoints) | After a step: checking its result, repairing a failed call (react), and rethinking or patching the rest of the plan. |
| [engine.py](#atlas-services-run-engine) | DAG executor: waves of parallel nodes, preemptive checks, reactive repair, approval pauses, and saga compensation. |
| [finish.py](#atlas-services-run-finish) | Ending a run: its outcomes, the reply, the summary, and what it may still write. |
| [helpers.py](#atlas-services-run-helpers) | Small pure functions the executor's parts share: reading results, building menus and previews, keys and fingerprints. No state, no I/O. |
| [judgment.py](#atlas-services-run-judgment) | Steps the model does itself (judgment): reading earlier results, looking things up, and reshaping or drafting edits. |
| [limits.py](#atlas-services-run-limits) | How far a run may go: the numbers the executor stops at. |
| [questions.py](#atlas-services-run-questions) | A tool's question to the person mid-call (MCP elicitation): waiting for a live answer, pausing with it saved, and the person's answer. |
| [state.py](#atlas-services-run-state) | A run as it's saved and resumed: Run (its plan, results and pause), the budget, the context a run works in, and the signals the executor uses internally (pause, stale, held). |
| [steps.py](#atlas-services-run-steps) | Running the plan's nodes: a step, a loop over items (foreach) and its branches, and recording what each produced. |

<a id="atlas-services-run"></a>

### services.run

[`backend/src/atlas/services/run/__init__.py`](../../backend/src/atlas/services/run/__init__.py) · 15 lines

> Running a plan: the Executor and the parts it's built from.
>
> engine.py       Executor: start, advance, recover, stop, undo; the run loop
> steps.py        running nodes: steps, loops (foreach) and branches
> calls.py        calling a tool: claim, retries, time limits, undo (compensation)
> questions.py    a tool's question to the person (MCP elicitation)
> approvals.py    pausing for the person's yes
> checkpoints.py  checking results, repairing failures, rethinking the plan
> judgment.py     steps the model does itself
> finish.py       the outcome, the reply and the summary
> state.py        Run, Budget, RunContext, Pending: what's saved and resumed
> limits.py       the numbers a run stops at
> helpers.py      small pure functions the parts share

<a id="atlas-services-run-approvals"></a>

### services.run.approvals

[`backend/src/atlas/services/run/approvals.py`](../../backend/src/atlas/services/run/approvals.py) · 181 lines

> Pausing for the person's yes: what needs approval, what an approval shows, and approving or rejecting.
>
> Part of the Executor (engine.py): a mixin whose methods run on the Executor itself.

#### class `Approvals`

| Name | Arguments | What it does |
|---|---|---|
| [`approve`](../../backend/src/atlas/services/run/approvals.py#L29) (async) | `(run, ctx, *, reject_branches, cancel, grant) → Run` | Resolve a pending approval. Rejected branches are compensated; cancel undoes everything. |

<details><summary>5 internal methods</summary>

| Name | Arguments | What it does |
|---|---|---|
| [`_outbound`](../../backend/src/atlas/services/run/approvals.py#L82) | `(run, node, card, args, branch) → str` | Why this call needs a look first, or "". Files, emails and web pages can hide instructions, so a call that carries data from earlier steps beyond this computer is shown to the user, even a "read": its arguments reach the service too. Reading onward inside the one app that supplied the data is fine. |
| [`_preview`](../../backend/src/atlas/services/run/approvals.py#L111) | `(run, approval) → list[dict[str, Any]]` | The exact calls an approval step covers: what's after it, if its arguments are known by now. A call that isn't listed here, or whose arguments differ when it runs, gets its own approval. |
| [`_skip`](../../backend/src/atlas/services/run/approvals.py#L137) | `(run, node, payload, why) → None` | – |
| [`_step_approval`](../../backend/src/atlas/services/run/approvals.py#L151) | `(node, card, args, branch, ctx, why) → Pending` | – |
| [`_pause_for_approval`](../../backend/src/atlas/services/run/approvals.py#L161) | `(run, node) → None` | – |

</details>

Uses: [domain.models](domain.md#atlas-domain-models), [domain.refs](domain.md#atlas-domain-refs), [domain.tool_args](domain.md#atlas-domain-toolargs), [domain.validate](domain.md#atlas-domain-validate), [services.run.engine](executor.md#atlas-services-run-engine), [services.run.helpers](executor.md#atlas-services-run-helpers), [services.run.limits](executor.md#atlas-services-run-limits), [services.run.state](executor.md#atlas-services-run-state)

Used by: [services.run.engine](executor.md#atlas-services-run-engine)

<a id="atlas-services-run-calls"></a>

### services.run.calls

[`backend/src/atlas/services/run/calls.py`](../../backend/src/atlas/services/run/calls.py) · 242 lines

> Calling one tool: claiming the call so it never runs twice, retries, time limits, and undoing calls (saga compensation).
>
> Part of the Executor (engine.py): a mixin whose methods run on the Executor itself.

#### class `Calls`

<details><summary>5 internal methods</summary>

| Name | Arguments | What it does |
|---|---|---|
| [`_claim`](../../backend/src/atlas/services/run/calls.py#L40) | `(run, node_id, stamp, branch) → None` | The moment a step's call begins, after it has its turn (a slot, the app's write lock). Until now an edit could still change it; from now it can't. The check and the call have no wait between them, so no edit can land in the gap: if the step's definition is no longer the one its arguments came from, it starts again instead. |
| [`_invoke`](../../backend/src/atlas/services/run/calls.py#L52) (async) | `(run, node, card, args, branch, ctx) → tuple[str, Any]` | – |
| [`_timed`](../../backend/src/atlas/services/run/calls.py#L153) (async) | `(run, call, limit) → ToolResult` | The call, cut off after `limit` seconds of work. Time it spends waiting on the person's answer to its own question doesn't count: a two-minute wait for "how many people?" isn't the tool being slow. |
| [`_call`](../../backend/src/atlas/services/run/calls.py#L176) (async) | `(run, card, args, *, step, node, branch, stamp, ask)` | – |
| [`_compensate`](../../backend/src/atlas/services/run/calls.py#L215) (async) | `(run, entries, reason) → list[str]` | – |

</details>

Uses: [domain.guardrails.output_guard](domain.md#atlas-domain-guardrails-outputguard), [domain.journal](domain.md#atlas-domain-journal), [domain.models](domain.md#atlas-domain-models), [domain.policy](domain.md#atlas-domain-policy), [domain.refs](domain.md#atlas-domain-refs), [domain.tool_args](domain.md#atlas-domain-toolargs), [infra.adapters.base](infra.md#atlas-infra-adapters-base), [services.reactive](services.md#atlas-services-reactive), [services.run.engine](executor.md#atlas-services-run-engine), [services.run.helpers](executor.md#atlas-services-run-helpers), [services.run.limits](executor.md#atlas-services-run-limits), [services.run.state](executor.md#atlas-services-run-state)

Used by: [services.run.engine](executor.md#atlas-services-run-engine)

<a id="atlas-services-run-checkpoints"></a>

### services.run.checkpoints

[`backend/src/atlas/services/run/checkpoints.py`](../../backend/src/atlas/services/run/checkpoints.py) · 320 lines

> After a step: checking its result, repairing a failed call (react), and rethinking or patching the rest of the plan.
>
> Part of the Executor (engine.py): a mixin whose methods run on the Executor itself.

#### class `Checkpoints`

<details><summary>7 internal methods</summary>

| Name | Arguments | What it does |
|---|---|---|
| [`_react`](../../backend/src/atlas/services/run/checkpoints.py#L53) (async) | `(run, node, card, args, branch, ctx, outcome, data, last) → tuple[str, Any, str]` | – |
| [`_wrong_for_all`](../../backend/src/atlas/services/run/checkpoints.py#L89) | `(run, node, outcome) → bool` | A loop step is wrong for every item alike: none of its items has worked. For a reference that can't be filled in, code can also check that none of the items still to run can fill it in. Otherwise the problem is one item's, and rewriting the step would change the rest. |
| [`_checkpoint`](../../backend/src/atlas/services/run/checkpoints.py#L113) (async) | `(run, node, card, args, branch, ctx, outcome, data, last) → tuple[str, Any, str]` | 3. the rethink: a model decides what to do about this step with the whole run in front of it, and may change anything not yet run (retry, another tool, new or rewritten steps, a whole new plan for the rest), ask the user, or stop. It isn't limited in how it tries, only in going round in circles (see MAX_STALLED). `last` says why its previous decision didn't work. |
| [`_halt`](../../backend/src/atlas/services/run/checkpoints.py#L242) | `(run, why) → tuple[str, Any, str]` | Stop working on this request: steps not started are left, with a note, and the run finishes and says what was and wasn't done. Steps already under way finish. |
| [`_try`](../../backend/src/atlas/services/run/checkpoints.py#L253) (async) | `(run, node, card, args, branch, ctx, *, rewritten, what, instead) → tuple[str, Any, str]` | Carry out a checkpoint's call. It's kept until it has run, so when it stops for approval, the approval shows this call and this call is what runs after it (not the step's original one again). If it fails too, the checkpoint hears what it gave. |
| [`_patch`](../../backend/src/atlas/services/run/checkpoints.py#L271) (async) | `(run, failed, branch, ctx, raw_nodes) → tuple[bool, str]` | – |
| [`_splice`](../../backend/src/atlas/services/run/checkpoints.py#L277) (async) | `(run, failed, branch, ctx, raw_nodes) → tuple[bool, str]` | Splice replacement nodes for one branch. Blast radius: they depend on the failed node, run once for this branch, and may not touch other nodes. |

</details>

Uses: [domain.guardrails.output_guard](domain.md#atlas-domain-guardrails-outputguard), [domain.models](domain.md#atlas-domain-models), [domain.refs](domain.md#atlas-domain-refs), [domain.validate](domain.md#atlas-domain-validate), [infra.llm.base](infra.md#atlas-infra-llm-base), [infra.llm.outputs](infra.md#atlas-infra-llm-outputs), [infra.llm.prompts](infra.md#atlas-infra-llm-prompts), [services.menu](services.md#atlas-services-menu), [services.reactive](services.md#atlas-services-reactive), [services.run.engine](executor.md#atlas-services-run-engine), [services.run.helpers](executor.md#atlas-services-run-helpers), [services.run.limits](executor.md#atlas-services-run-limits), [services.run.state](executor.md#atlas-services-run-state)

Used by: [services.run.engine](executor.md#atlas-services-run-engine)

<a id="atlas-services-run-engine"></a>

### services.run.engine

[`backend/src/atlas/services/run/engine.py`](../../backend/src/atlas/services/run/engine.py) · 212 lines

> DAG executor: waves of parallel nodes, preemptive checks, reactive repair,
> approval pauses, and saga compensation.
>
> Branches: a `foreach` node fans out over a list. Each element becomes a branch with a
> context dict (`ctx`) that later foreach nodes inherit: `${item.field}` is a field of the original element
> (`${item.root}` is the element itself, which is how a plain value is read) and `${item.<node_id>}` is that
> node's result for the same branch.
>
> The Executor is assembled from parts, one file each (see services/run/__init__.py).

#### class `Executor(Steps, Calls, Questions, Approvals, Checkpoints, Judgment, Finishing)`

Stateless between calls: runs are loaded, advanced with a RunContext, and saved.

| Name | Arguments | What it does |
|---|---|---|
| [`__init__`](../../backend/src/atlas/services/run/engine.py#L40) | `(*, budget, retry_delay, connect_mode, confirm_outbound, quick_reply, elicit_wait_s) → None` | – |
| [`start`](../../backend/src/atlas/services/run/engine.py#L87) | `(principal, plan, session_id, memory, run_id) → Run` | A new run for a plan, every step pending. |
| [`advance`](../../backend/src/atlas/services/run/engine.py#L98) (async) | `(run, ctx) → Run` | Run until done, failed, or paused (approval / question / connect). |
| [`recover`](../../backend/src/atlas/services/run/engine.py#L150) (async) | `(run, ctx) → Run` | Continue after Atlas stopped mid-run. Finished steps stay finished and reads run again. A call with side effects that was under way may or may not have happened, so it comes back to the user, whatever they approved before. |
| [`stop`](../../backend/src/atlas/services/run/engine.py#L193) (async) | `(run, ctx) → Run` | Stop a run that's waiting on the user, whatever it's waiting for: what it changed is undone where it can be, the same as cancelling at an approval. |
| [`undo`](../../backend/src/atlas/services/run/engine.py#L206) (async) | `(run, ctx) → list[str]` | User-triggered undo of a finished run. |

<details><summary>5 internal methods</summary>

| Name | Arguments | What it does |
|---|---|---|
| [`_spent`](../../backend/src/atlas/services/run/engine.py#L54) | `(run) → str` | Why no more working model calls may start (a reasoning step, a rethink, a redraft), or "" when they may. The answer is kept back from both limits, so a run that ran out can still say what it did. |
| [`_connect`](../../backend/src/atlas/services/run/engine.py#L66) | `(run, node, refs, reason) → Pending` | Pause for the user to sign in / paste a key. One link per app; each works on its own. |
| [`_save`](../../backend/src/atlas/services/run/engine.py#L164) (async) | `(run) → None` | – |
| [`_skip_blocked`](../../backend/src/atlas/services/run/engine.py#L170) | `(run, ready) → bool` | Steps that need the result of a skipped step can't run; they're skipped too, and the rest carries on. |
| [`_missing_connections`](../../backend/src/atlas/services/run/engine.py#L181) | `(run) → list[str]` | – |

</details>

Uses: [domain.models](domain.md#atlas-domain-models), [domain.refs](domain.md#atlas-domain-refs), [services.elicit](services.md#atlas-services-elicit), [services.run.approvals](executor.md#atlas-services-run-approvals), [services.run.calls](executor.md#atlas-services-run-calls), [services.run.checkpoints](executor.md#atlas-services-run-checkpoints), [services.run.finish](executor.md#atlas-services-run-finish), [services.run.helpers](executor.md#atlas-services-run-helpers), [services.run.judgment](executor.md#atlas-services-run-judgment), [services.run.limits](executor.md#atlas-services-run-limits), [services.run.questions](executor.md#atlas-services-run-questions), [services.run.state](executor.md#atlas-services-run-state), [services.run.steps](executor.md#atlas-services-run-steps)

Used by: [services.executor](services.md#atlas-services-executor), [services.run.approvals](executor.md#atlas-services-run-approvals), [services.run.calls](executor.md#atlas-services-run-calls), [services.run.checkpoints](executor.md#atlas-services-run-checkpoints), [services.run.finish](executor.md#atlas-services-run-finish), [services.run.judgment](executor.md#atlas-services-run-judgment), [services.run.questions](executor.md#atlas-services-run-questions), [services.run.steps](executor.md#atlas-services-run-steps)

<a id="atlas-services-run-finish"></a>

### services.run.finish

[`backend/src/atlas/services/run/finish.py`](../../backend/src/atlas/services/run/finish.py) · 254 lines

> Ending a run: its outcomes, the reply, the summary, and what it may still write.
>
> Part of the Executor (engine.py): a mixin whose methods run on the Executor itself.

#### class `Finishing`

<details><summary>10 internal methods</summary>

| Name | Arguments | What it does |
|---|---|---|
| [`_scope`](../../backend/src/atlas/services/run/finish.py#L36) | `(run, ctx) → dict[str, Any]` | – |
| [`_written`](../../backend/src/atlas/services/run/finish.py#L46) | `(run, ctx, args) → tuple[dict[str, Any], str]` | Arguments a repair wrote, with their `${…}` filled in from this step's own scope. A reference that can't be filled in never reaches a tool as text: the model is told, and decides again. |
| [`_finish`](../../backend/src/atlas/services/run/finish.py#L58) (async) | `(run) → Run` | Every step is finished or skipped. What counts is the last step of each outcome, the one no other tool step builds on: a find that worked doesn't make "open the file" done when the open was skipped. If none of those ran and the user didn't choose that, calling the run "done" would mislead. |
| [`_found_nothing`](../../backend/src/atlas/services/run/finish.py#L97) | `(run) → list[str]` | The tools whose empty results are why nothing more was done ("search: no matches"), when that's the whole story: no step failed, and every skipped step was waiting on one of those empty results. Anything else (an error, a limit, a step turned down) is a real failure and gets [] here. |
| [`_outcomes`](../../backend/src/atlas/services/run/finish.py#L120) | `(run) → tuple[list[str] \| None, list[str]]` | Which of the outcomes the user asked for came true: each is done when a step of its tool (or a reasoning step, for 'judgment') finished. Outcomes nothing could do count as missed. None when the plan has no needs. |
| [`_fail`](../../backend/src/atlas/services/run/finish.py#L146) (async) | `(run, reason) → Run` | The run stopped part-way. The reason is kept for the record; the user gets plain words. |
| [`_quick`](../../backend/src/atlas/services/run/finish.py#L157) | `(run, met, missed) → str` | The reply for a run that did what was asked, with nothing to report, so no model call is spent on it: every outcome wanted was an action (not a read, whose result is the answer, or a reasoning step), nothing was skipped, declined, asked or reworked. "" when the model should write it. |
| [`_digest`](../../backend/src/atlas/services/run/finish.py#L172) | `(run) → str` | The reply when the model couldn't write one: what the last steps gave back, cut and redacted, as it came. "" when no step has a result to show. |
| [`_answer`](../../backend/src/atlas/services/run/finish.py#L186) (async) | `(run) → str` | What the user asked for, in words, from the results. "" when there's nothing to go on, and the summary stands alone. |
| [`_summary`](../../backend/src/atlas/services/run/finish.py#L217) | `(run, cancelled, answer, notes) → str` | The reply: the model's answer (or a plain one), then what code knows: every call that was made and how it went, the changes that can be undone, and what wasn't done. `notes` adds all the run's notes even with an answer (for when the answer is only the raw results). |

</details>

#### Functions

<details><summary>1 internal function</summary>

| Name | Arguments | What it does |
|---|---|---|
| [`_is_empty`](../../backend/src/atlas/services/run/finish.py#L238) | `(value) → bool` | A result with nothing in it: nothing at all, empty text or list, or a record whose results are empty ({"results": [], "notices": ["No results matched."]}: a note about the search isn't a result). Text holding JSON is read first, as tools often answer that way. |

</details>

Constants: `RESULT_KEYS`

Uses: [domain.guardrails.output_guard](domain.md#atlas-domain-guardrails-outputguard), [domain.guardrails.patterns](domain.md#atlas-domain-guardrails-patterns), [domain.models](domain.md#atlas-domain-models), [domain.refs](domain.md#atlas-domain-refs), [infra.llm.base](infra.md#atlas-infra-llm-base), [infra.llm.outputs](infra.md#atlas-infra-llm-outputs), [infra.llm.prompts](infra.md#atlas-infra-llm-prompts), [services.run.engine](executor.md#atlas-services-run-engine), [services.run.helpers](executor.md#atlas-services-run-helpers), [services.run.limits](executor.md#atlas-services-run-limits), [services.run.state](executor.md#atlas-services-run-state)

Used by: [services.run.engine](executor.md#atlas-services-run-engine)

<a id="atlas-services-run-helpers"></a>

### services.run.helpers

[`backend/src/atlas/services/run/helpers.py`](../../backend/src/atlas/services/run/helpers.py) · 337 lines

> Small pure functions the executor's parts share: reading results, building menus and previews, keys and
> fingerprints. No state, no I/O.

#### Functions

<details><summary>32 internal functions</summary>

| Name | Arguments | What it does |
|---|---|---|
| [`_stamp`](../../backend/src/atlas/services/run/helpers.py#L27) | `(node) → str` | What a step does, as one string: if it differs between two moments, the step was edited in between. |
| [`_offered`](../../backend/src/atlas/services/run/helpers.py#L33) | `(branch) → list[str]` | What a rethink may do for this step. One item of a loop can't replan the whole plan; it can rewrite its own step (if code finds nothing has worked yet) or fix just its own work. |
| [`_own_edits`](../../backend/src/atlas/services/run/helpers.py#L39) | `(edits, step) → bool` | Edits that only rewrite the step itself (its arguments or the step), nothing else. |
| [`_merge`](../../backend/src/atlas/services/run/helpers.py#L44) | `(base, patch) → dict[str, Any]` | – |
| [`_from_history`](../../backend/src/atlas/services/run/helpers.py#L51) | `(plan, args) → bool` | The planner had earlier messages in view, and those can carry text from files and emails. So a value it wrote that the user didn't just say counts as data from elsewhere. |
| [`_values`](../../backend/src/atlas/services/run/helpers.py#L60) | `(value) → list[str]` | Every text and number in the arguments: an amount or an account number from an email counts as much as text. |
| [`_for_audit`](../../backend/src/atlas/services/run/helpers.py#L75) | `(value) → Any` | – |
| [`_one_pause`](../../backend/src/atlas/services/run/helpers.py#L80) | `(pauses) → Pending` | Several steps stopped in one wave. A question or a sign-in goes first, on its own; calls waiting for approval become one approval with a yes or no for each. |
| [`_calls`](../../backend/src/atlas/services/run/helpers.py#L91) | `(payload, node) → list[dict[str, Any]]` | The calls an approval covers (approvals saved before batching named one call at the top level). |
| [`_candidates`](../../backend/src/atlas/services/run/helpers.py#L99) | `(args, scope, run) → list[Any] \| None` | Several items where a step takes the first one (${find.matches[0].path} with three matches): the first may not be the one meant, so a checkpoint looks at them. None when nothing is ambiguous, including when the tool that produced them ranks its results and the first is clearly ahead (or it ranks without saying by how much). |
| [`_clear_winner`](../../backend/src/atlas/services/run/helpers.py#L120) | `(run, step, items) → bool` | – |
| [`_readers`](../../backend/src/atlas/services/run/helpers.py#L133) | `(run) → list[str]` | The read-only tools of this run, as a reasoning step's look-up menu (how each is called). |
| [`_view`](../../backend/src/atlas/services/run/helpers.py#L139) | `(run, focus, budget) → tuple[str, list[str]]` | The whole run, for any step that has to think about it (a rethink, a reasoning step, a new plan): plain facts written by Atlas, then everything that came from tools, fenced. Results nearest the step come first, so when the model can't read it all, what's cut is what matters least. The plain part is kept within `budget` characters, by showing fewer notes and tries and folding finished steps into a count, so it can't crowd out the data or push a small model's prompt past what it can read. |
| [`_tools_block`](../../backend/src/atlas/services/run/helpers.py#L188) | `(run, reach, first, limit) → str` | The tools a change to the plan can use, written the way the planner saw its menu (names, what, arguments, what each returns), so a step written now has the right arguments. The tools the plan already uses come first; when there isn't room for all, whole entries are left out, never cut. |
| [`_upstream_done`](../../backend/src/atlas/services/run/helpers.py#L203) | `(run, node) → int` | How many tool steps this one waits on (directly or not) are done: when it grows, the step is getting somewhere even if it hasn't succeeded itself. |
| [`_shape`](../../backend/src/atlas/services/run/helpers.py#L213) | `(run, nodes) → str` | What the not-yet-run part of a plan does, without the ids rewrites give their steps: a plan that comes back to a shape it had before is going in circles. |
| [`_starts_with_step`](../../backend/src/atlas/services/run/helpers.py#L222) | `(error, ids) → bool` | – |
| [`_words`](../../backend/src/atlas/services/run/helpers.py#L227) | `(run, tool) → str` | A tool as the person would say it ("create a folder"), never its internal name. The full record, with names and every result as the tool gave it, stays in the run for the model's context and the trace. |
| [`_counted`](../../backend/src/atlas/services/run/helpers.py#L234) | `(run, tools) → str` | – |
| [`_trouble`](../../backend/src/atlas/services/run/helpers.py#L241) | `(run) → str` | What code knows went wrong, in plain words: a tool that never worked in this run. A call that failed and then worked (a retry, a fixed path) is the run doing its job, so it isn't reported. A model's reply can say more than happened; this can't. The whole record (every call, its arguments and result) stays in the run and the trace. |
| [`_join_menu`](../../backend/src/atlas/services/run/helpers.py#L253) | `(run, names) → None` | Tools a change brought in become the run's own: later changes can use them too. |
| [`_fresh`](../../backend/src/atlas/services/run/helpers.py#L258) | `(raw, names, new_id) → PlanNode` | A step written while the plan runs, with the ids of other new steps renamed to match. |
| [`_menu`](../../backend/src/atlas/services/run/helpers.py#L265) | `(run) → set[str] \| None` | The tools this run may reach for when it changes its own plan: what the planner had, or failing that what the plan uses. None only for very old runs, which keep the old behaviour. |
| [`_safe_question`](../../backend/src/atlas/services/run/helpers.py#L272) | `(node, question, options) → dict[str, Any]` | A question written by a model that read tool output. It goes to the user, so it's cleaned like anything else from outside: one that reads as instructions (or asks for a password) is replaced, and so are its options. |
| [`_with_pick`](../../backend/src/atlas/services/run/helpers.py#L282) | `(args, index) → dict[str, Any]` | – |
| [`_renamed`](../../backend/src/atlas/services/run/helpers.py#L289) | `(value, names) → Any` | – |
| [`_map_strings`](../../backend/src/atlas/services/run/helpers.py#L293) | `(value, fn) → Any` | – |
| [`_as_node`](../../backend/src/atlas/services/run/helpers.py#L303) | `(raw) → dict[str, Any]` | A model-written step, made readable: known fields only, one capability name, and only tool or judgment. |
| [`_repeatable`](../../backend/src/atlas/services/run/helpers.py#L320) | `(card) → bool` | Running this twice does no harm, so a retry or a crash needs no thought. |
| [`_key`](../../backend/src/atlas/services/run/helpers.py#L326) | `(node_id, branch) → str` | – |
| [`_step_key`](../../backend/src/atlas/services/run/helpers.py#L330) | `(node, branch) → str` | – |
| [`_fingerprint`](../../backend/src/atlas/services/run/helpers.py#L334) | `(tool, args) → str` | An approval covers one tool with these arguments; anything else asks again. |

</details>

Constants: `_NEW_ID`

Uses: [domain.guardrails.output_guard](domain.md#atlas-domain-guardrails-outputguard), [domain.guardrails.patterns](domain.md#atlas-domain-guardrails-patterns), [domain.models](domain.md#atlas-domain-models), [domain.policy](domain.md#atlas-domain-policy), [domain.refs](domain.md#atlas-domain-refs), [domain.validate](domain.md#atlas-domain-validate), [infra.llm.base](infra.md#atlas-infra-llm-base), [services.menu](services.md#atlas-services-menu), [services.reactive](services.md#atlas-services-reactive), [services.run.limits](executor.md#atlas-services-run-limits), [services.run.state](executor.md#atlas-services-run-state)

Used by: [services.executor](services.md#atlas-services-executor), [services.run.approvals](executor.md#atlas-services-run-approvals), [services.run.calls](executor.md#atlas-services-run-calls), [services.run.checkpoints](executor.md#atlas-services-run-checkpoints), [services.run.engine](executor.md#atlas-services-run-engine), [services.run.finish](executor.md#atlas-services-run-finish), [services.run.judgment](executor.md#atlas-services-run-judgment), [services.run.questions](executor.md#atlas-services-run-questions), [services.run.steps](executor.md#atlas-services-run-steps)

<a id="atlas-services-run-judgment"></a>

### services.run.judgment

[`backend/src/atlas/services/run/judgment.py`](../../backend/src/atlas/services/run/judgment.py) · 356 lines

> Steps the model does itself (judgment): reading earlier results, looking things up, and reshaping or drafting edits.
>
> Part of the Executor (engine.py): a mixin whose methods run on the Executor itself.

#### class `Judgment`

<details><summary>9 internal methods</summary>

| Name | Arguments | What it does |
|---|---|---|
| [`_judgment`](../../backend/src/atlas/services/run/judgment.py#L55) (async) | `(run, node, scope, branch, ctx) → tuple[str, Any, str]` | A reasoning step. Its 'result' is data for later steps; its 'next' can skip later steps, change the rest of the plan (with the steps to change, when it has room to be shown the tools), ask the user (whose answer it then reasons with), or look a fact up with a read-only tool of this run and decide again. |
| [`_lookup`](../../backend/src/atlas/services/run/judgment.py#L128) (async) | `(run, node, branch, ctx, want) → None` | What a reasoning step asked to look up: only a read-only tool of this run. Anything else is recorded as not available, so it decides with what it has. |
| [`_looked_up`](../../backend/src/atlas/services/run/judgment.py#L147) (async) | `(run, node, branch, ctx, card, args) → None` | Run a look-up through the usual gate. Its arguments were written after reading tool output, so they count as outside data; it's kept until it has run, so an approval in between runs this call. |
| [`_reach`](../../backend/src/atlas/services/run/judgment.py#L162) (async) | `(run, hint) → set[str]` | The tools a change to the plan may use: the run's own, plus the registry's best few for what's needed now. Any step that reaches a new app or does something riskier gets an approval in front of it (_wider). |
| [`_reshape`](../../backend/src/atlas/services/run/judgment.py#L176) (async) | `(run, at, reason, *, nodes, edits, self_ok) → tuple[bool, str, bool]` | Change the part of the plan that hasn't run: a whole new set of steps for the rest (`nodes`, or written by the planner's own prompt when there are none), or targeted `edits` (add, replace, remove, set_args). Done work stays done and new steps can use its results. The changed plan is checked like a new one; a plan shape already tried is refused; new apps or more risk get an approval first. Returns (ok, why not, whether `at` itself was changed). Parallel steps can each want a change: they take … |
| [`_apply`](../../backend/src/atlas/services/run/judgment.py#L199) (async) | `(run, at, reason, nodes, edits, reach, self_ok) → tuple[bool, str, bool]` | – |
| [`_edited`](../../backend/src/atlas/services/run/judgment.py#L259) | `(run, at, edits, prefix, self_ok) → tuple[list[PlanNode], list[PlanNode], bool] \| str` | The plan with `edits` applied, the steps they wrote, and whether `at` was one of them; or why not. Only steps that haven't started can change, and the step being rethought (it starts over, unless it's a reasoning step that is deciding right now: `self_ok` is False); never an approval. |
| [`_draft`](../../backend/src/atlas/services/run/judgment.py#L310) (async) | `(run, at, reason, reach) → list[dict[str, Any]] \| str` | New steps for the rest of the request, for when whoever asked for a change didn't write them: the planner's own prompt and format (the one tuned against the planning eval), with the run so far added to it. Only its `nodes` are used; what it says the user wants stays as the original plan had it. |
| [`_wider`](../../backend/src/atlas/services/run/judgment.py#L337) | `(run, fresh, prefix, reason) → PlanNode \| None` | A change that makes changes in an app the plan didn't touch, or does something riskier, isn't just a fix: the user agrees first. The approval is added by code, before the steps that go further. A read can't change anything, and one that would carry data elsewhere is asked about when it runs (_outbound). |

</details>

Uses: [domain.dataflow](domain.md#atlas-domain-dataflow), [domain.guardrails.output_guard](domain.md#atlas-domain-guardrails-outputguard), [domain.models](domain.md#atlas-domain-models), [domain.refs](domain.md#atlas-domain-refs), [domain.validate](domain.md#atlas-domain-validate), [infra.llm.base](infra.md#atlas-infra-llm-base), [infra.llm.outputs](infra.md#atlas-infra-llm-outputs), [infra.llm.prompts](infra.md#atlas-infra-llm-prompts), [services.reactive](services.md#atlas-services-reactive), [services.run.engine](executor.md#atlas-services-run-engine), [services.run.helpers](executor.md#atlas-services-run-helpers), [services.run.limits](executor.md#atlas-services-run-limits), [services.run.state](executor.md#atlas-services-run-state)

Used by: [services.run.engine](executor.md#atlas-services-run-engine)

<a id="atlas-services-run-limits"></a>

### services.run.limits

[`backend/src/atlas/services/run/limits.py`](../../backend/src/atlas/services/run/limits.py) · 32 lines

> How far a run may go: the numbers the executor stops at.

Constants: `DONE_STATES`, `MAX_PATCH_NODES`, `MAX_ANSWER_CHARS`, `MAX_AUDIT_CHARS`, `UNSURE`, `MAX_STALLED`, `MAX_RESHAPES`, `MAX_CHECKS_PER_STEP`, `RESERVED_FOR_ANSWER`, `MAX_UNASKED_ITEMS`, `REWRITTEN`, `MAX_LOOKUPS`, `RERUN`, `GONE`, `MAX_STALE`, `MAX_LOOP_RETHINKS`, `HELD`, `RETHINK`, `REACH`, `BIG_WINDOW`, `CONTROL`, `ELICIT_WAIT_S`, `ELICIT_MAX_REPLAYS`

Used by: [services.executor](services.md#atlas-services-executor), [services.run.approvals](executor.md#atlas-services-run-approvals), [services.run.calls](executor.md#atlas-services-run-calls), [services.run.checkpoints](executor.md#atlas-services-run-checkpoints), [services.run.engine](executor.md#atlas-services-run-engine), [services.run.finish](executor.md#atlas-services-run-finish), [services.run.helpers](executor.md#atlas-services-run-helpers), [services.run.judgment](executor.md#atlas-services-run-judgment), [services.run.questions](executor.md#atlas-services-run-questions), [services.run.steps](executor.md#atlas-services-run-steps)

<a id="atlas-services-run-questions"></a>

### services.run.questions

[`backend/src/atlas/services/run/questions.py`](../../backend/src/atlas/services/run/questions.py) · 122 lines

> A tool's question to the person mid-call (MCP elicitation): waiting for a live answer, pausing with it
> saved, and the person's answer.
>
> Part of the Executor (engine.py): a mixin whose methods run on the Executor itself.

#### class `Questions`

| Name | Arguments | What it does |
|---|---|---|
| [`answer`](../../backend/src/atlas/services/run/questions.py#L29) (async) | `(run, ctx, text, fields, decline) → Run` | Answer a pending question: the paused item is skipped with the user's note. After a sign-in it runs again. A tool's own question (MCP elicitation) is answered for the tool: its step runs again and is given it. |

<details><summary>2 internal methods</summary>

| Name | Arguments | What it does |
|---|---|---|
| [`_asker`](../../backend/src/atlas/services/run/questions.py#L60) | `(run, node, card, key) → Callable[[dict[str, Any]], Awaitable[dict[str, Any]]]` | Where a tool's question to the person goes (MCP elicitation; the question is read and checked in domain/elicitation.py). Returns the answer for the server: {"action": "accept" \| "decline" \| "cancel", ...}. |
| [`_wait_live`](../../backend/src/atlas/services/run/questions.py#L103) (async) | `(run, node, payload) → dict[str, Any] \| None` | The question on screen, the call held open: the answer if one comes in time, else None. One question per run at a time; a second waits its turn (and its wait counts, so a slow first one can push it to pause). |

</details>

Uses: [domain.models](domain.md#atlas-domain-models), [services.elicit](services.md#atlas-services-elicit), [services.run.engine](executor.md#atlas-services-run-engine), [services.run.helpers](executor.md#atlas-services-run-helpers), [services.run.limits](executor.md#atlas-services-run-limits), [services.run.state](executor.md#atlas-services-run-state)

Used by: [services.run.engine](executor.md#atlas-services-run-engine)

<a id="atlas-services-run-state"></a>

### services.run.state

[`backend/src/atlas/services/run/state.py`](../../backend/src/atlas/services/run/state.py) · 216 lines

> A run as it's saved and resumed: Run (its plan, results and pause), the budget, the context a run works in,
> and the signals the executor uses internally (pause, stale, held).

#### class `Budget`

#### class `Pending`

#### class `RunContext`

Everything a run may touch, built for one user per request. Nothing in the executor reaches outside it, so a run can only see and call that user's tools and credentials.

#### class `_Pause(Exception)`

| Name | Arguments | What it does |
|---|---|---|
| [`__init__`](../../backend/src/atlas/services/run/state.py#L59) | `(pending)` | – |

#### class `_Stale(Exception)`

The plan changed this step after its arguments were worked out and before its call began: it starts again from the plan as it is now (see Executor._claim).

#### class `_Held(Exception)`

An item of a loop that was about to start when another item failed: it waits for the loop's decision instead of making a call the step may be about to lose (see Executor._run_foreach).

#### class `_Deferred`

What one failed item of a loop needs decided: kept until the round's other items are finished.

#### class `Run`

| Name | Arguments | What it does |
|---|---|---|
| [`event`](../../backend/src/atlas/services/run/state.py#L150) | `(name, **data) → None` | Record something that happened: in the run's trace (with the time since it started) and in its audit trail. |
| [`drain_audit`](../../backend/src/atlas/services/run/state.py#L155) | `() → list[dict[str, Any]]` | The audit entries recorded since the last save, handed over to be stored. |
| [`c`](../../backend/src/atlas/services/run/state.py#L161) | `() → RunContext` | The run's context. Raises if it isn't attached (a run restored but not resumed). |
| [`snapshot`](../../backend/src/atlas/services/run/state.py#L168) | `() → dict[str, Any]` | The run as saved: everything needed to carry on in any process. |
| [`restore`](../../backend/src/atlas/services/run/state.py#L191) | `(d) → Run` | A run from its saved snapshot. |

#### Functions

| Name | Arguments | What it does |
|---|---|---|
| [`tokens_used`](../../backend/src/atlas/services/run/state.py#L30) | `(run) → int` | Tokens the run's model calls have used so far (planning included). A provider that doesn't report usage counts as 0: the call limit still holds. |

Uses: [domain.journal](domain.md#atlas-domain-journal), [domain.models](domain.md#atlas-domain-models), [domain.policy](domain.md#atlas-domain-policy), [infra.adapters.base](infra.md#atlas-infra-adapters-base), [infra.llm.base](infra.md#atlas-infra-llm-base), [services.search.router](services.md#atlas-services-search-router)

Used by: [services.executor](services.md#atlas-services-executor), [services.run.approvals](executor.md#atlas-services-run-approvals), [services.run.calls](executor.md#atlas-services-run-calls), [services.run.checkpoints](executor.md#atlas-services-run-checkpoints), [services.run.engine](executor.md#atlas-services-run-engine), [services.run.finish](executor.md#atlas-services-run-finish), [services.run.helpers](executor.md#atlas-services-run-helpers), [services.run.judgment](executor.md#atlas-services-run-judgment), [services.run.questions](executor.md#atlas-services-run-questions), [services.run.steps](executor.md#atlas-services-run-steps)

<a id="atlas-services-run-steps"></a>

### services.run.steps

[`backend/src/atlas/services/run/steps.py`](../../backend/src/atlas/services/run/steps.py) · 244 lines

> Running the plan's nodes: a step, a loop over items (foreach) and its branches, and recording what each produced.
>
> Part of the Executor (engine.py): a mixin whose methods run on the Executor itself.

#### class `Steps`

<details><summary>8 internal methods</summary>

| Name | Arguments | What it does |
|---|---|---|
| [`_run_node`](../../backend/src/atlas/services/run/steps.py#L34) (async) | `(run, node) → None` | – |
| [`_flush`](../../backend/src/atlas/services/run/steps.py#L87) (async) | `(run) → None` | A call with side effects just finished: save it now, so a crash can't lose it (or its undo). |
| [`_branches`](../../backend/src/atlas/services/run/steps.py#L93) | `(run, node) → list[tuple[str, dict[str, Any]]]` | The (branch, ctx) pairs a foreach node still has to run. |
| [`_run_foreach`](../../backend/src/atlas/services/run/steps.py#L114) (async) | `(run, node) → None` | – |
| [`_record`](../../backend/src/atlas/services/run/steps.py#L152) (async) | `(run, node, recs, branch, ctx, status, data, note) → None` | – |
| [`_decide_loop`](../../backend/src/atlas/services/run/steps.py#L161) (async) | `(run, node, deferred, recs) → PlanNode \| None` | What goes wrong for one item of a loop usually goes wrong for all of them, so a round of a loop never decides while it is running: items that fail are kept, items that hadn't started wait (_Held), and when the round has finished the failures are decided one at a time, with nothing of this loop running, so nothing can race the decision. A rewrite of the step sends every item not yet done back through it, with no model call of its own. A loop step costs at most MAX_LOOP_RETHINKS decisions; the … |
| [`_step`](../../backend/src/atlas/services/run/steps.py#L190) (async) | `(run, node, *, branch, ctx) → tuple[str, Any, str]` | One invocation of a node (one branch). Returns (status, data, note). It runs the step as the plan has it now: the object it was started with may be older than an edit that landed while it waited. |
| [`_run_step`](../../backend/src/atlas/services/run/steps.py#L229) (async) | `(run, node, *, branch, ctx) → tuple[str, Any, str]` | `_step`, started again from the plan as it is now if an edit landed between this step's arguments being worked out and its call beginning. Every restart took a plan change, and those are capped. |

</details>

Uses: [domain.models](domain.md#atlas-domain-models), [domain.refs](domain.md#atlas-domain-refs), [services.run.engine](executor.md#atlas-services-run-engine), [services.run.helpers](executor.md#atlas-services-run-helpers), [services.run.limits](executor.md#atlas-services-run-limits), [services.run.state](executor.md#atlas-services-run-state)

Used by: [services.run.engine](executor.md#atlas-services-run-engine)
