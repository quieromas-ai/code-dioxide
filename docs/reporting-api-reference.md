# Reporting API reference

The fields of each [Reporting API](reporting-api.md) response.

Units: `*_usd` US dollars (list prices), `*_s` seconds, `*tokens*` tokens, times ISO 8601 UTC.

**`/metrics/usage`**: `group_by` `agent`, `model`, `project`, `kind`, `status`.

| Column | Meaning |
|---|---|
| `cost_usd`, `tokens` | the attempts' shares (see **Cost** in [Reporting API](reporting-api.md)) |
| `input_tokens`, `output_tokens`, `cache_read_tokens`, `cache_write_tokens` | the per-model split (see **Per model** in [Reporting API](reporting-api.md)) |
| `unattributed_tokens` | tokens no split covers |
| `attempts` | attempts ended in the row, plus open ones (`partial`) |
| `uncounted_attempts`, `cost_complete` | attempts whose spend is missing; `cost_complete` is false when there are any |
| `tasks` | distinct tasks |

**`/metrics/time`**: `group_by` `agent`, `project`, `kind`, `status`; all columns seconds.

| Column | Meaning (counted when it ended) |
|---|---|
| `queued_s` | creation to the first attempt's start |
| `running_s` | attempts' running time (an open attempt: start to now, `partial`) |
| `human_wait_s` | an attempt ending `needs_human` to the answer, cancel or task end |
| `rate_limit_wait_s` | a rate-limit retry to the next start or cancel, at most until the retry was due |
| `backoff_wait_s` | the same for other retries and sweep requeues |
| `tasks` | distinct tasks |

**`/metrics/reliability`**: `group_by` `agent`, `project`, `kind`; all columns counts.

| Column | Meaning |
|---|---|
| `submitted` | tasks created |
| `completed`, `failed`, `cancelled` | tasks reaching that status, at `completed_at` |
| `attempts` | attempts ended (plus open ones) = first attempts + `resumes` + `fresh_restarts`; equals usage `attempts` |
| `resumes`, `fresh_restarts` | attempts started by resuming the session / by a fresh session |
| `answer_resumes`, `transient_resumes`, `corrective_resumes`, `stage_failed_resumes`, `rate_limit_resumes`, `unattributed_resumes` | `resumes` by cause (`attempt_started.cause`); they sum to `resumes`. `rate_limit_resumes` covers `rate_limited` and `rate_limited_fallback`; `unattributed_resumes` counts old events (written before `cause`) with nothing to derive a cause from, normally 0. `resumes` is not the recovery budget (`recovery.resumes` on `/tasks/{id}`): answers use none, fresh restarts use one, sweep re-queues and retries cancelled before launch make them differ. `corrective_resumes` / `stage_failed_resumes` count claimed attempts at their end, `call_retries` / `stage_retries` the scheduling events |
| `call_retries` | corrective retries after the parent miscalled the workflow (`retry_scheduled`, `why: corrective`) |
| `stage_retries` | retries after a stage failed (`why: stage_failed`) |
| `tasks_with_fallback` | tasks at their first `model_fallback` |
| `killed` | attempts ended by a kill (cancel, stall, timeout, call violations) |
| `auth_failed`, `permission_denied` | those events |

**`/metrics/stages`**: `group_by` `stage`, `stage_agent`, `model`, `project`; columns
`stage_tokens` (context size, not billed), `tool_calls`, `duration_s`, `runs`, `cached_runs`,
`billed_input_tokens`, `billed_output_tokens`, `billed_cache_read_tokens`,
`billed_cache_write_tokens`, `turns` (billed, from the stage transcripts; a row replayed from
cache keeps the measured run's), `estimated_cost_usd`, `cost_basis` (`exact` only if every summed stage is, null if any
completed stage is unknown), `tasks` (see **Stages** and **Stage cost** in
[Reporting API](reporting-api.md)).

**`/metrics/savings`**: `group_by` `agent`, `project`, `stage`; columns `cached_stages`,
`deduplicated_submissions`, `est_stage_tokens_saved` (see **Savings** in [Reporting API](reporting-api.md)).

**`/metrics/overhead`**: no `group_by`; columns `summaries`, `cost_usd`, `tokens`.

**`/tasks` rows**: `task_id`, `agent`, `kind`, `status`, `priority`, `created_at`,
`started_at`, `completed_at`, `stage` (lifecycle: the current stage), `cost_usd`,
`uncounted_attempts`, `cost_complete` (false while the task runs), `submitted_by`, `title`,
`progress_note`, `progress_at`, `error_summary` (see **One-line text fields** below); admin and
content also `description`
(first 200 characters), `error`, `branch`, `worktree`. **`/tasks/{id}`** for the reports token: `task_id`,
`status`, `started_at`, `completed_at`, `stage`, `steps` (`label`, `phase`, `status`,
`started_count`, `cached`, `agent_id`, `started_at`, `finished_at`, `timing`), `running_steps`,
`resumes`, `session_id`, `run_id`, `cost_usd`, `cost_partial`, `tokens_used`, `waiting`,
`kill_reason`, `recovery` (`recovery.resumes` is the recovery budget used: transient resumes
and fresh restarts, never answers), `attempts_by_mode` (`first`, `resume`, `fresh`: claimed
attempts, answer resumes included), `uncounted_attempts`, `cost_complete`, `output`
(`tokens_used`, `cost_usd`; a lifecycle with a return adds `result`: `status`, `stage` and,
of its result, `branch` (same rule as the task's), `gate`, `review`, `merge_sha`, `merged`,
`approved_head`), `submitted_by`, `title`, `progress_note`, `progress_at`,
`error_summary`, `kind`, `agent`, `branch` (only when it is the branch template over the title
as shown, the `title` given at submit else the description's first line, shaped and capped,
without the closing `…` of a cut title; else null; admin and content: always
the branch, plus `branch_from_title`), `live`. `cost_complete` is false while the task runs (its
running attempt's spend is not final). `live` (null unless running and the stream has been read):
`last_activity_at`, `last_tool`, `in_flight_tool` and `in_flight_since` (a parent tool call
without a result yet; single tasks), `background_tasks` (`description` one line, redacted,
capped at 160; `type`; `started_at`): the session's running background tasks (a lifecycle's own
Workflow run is not listed). A session that ended its turn while one runs stays alive and writes
nothing until it finishes, so a quiet log with a background task listed is waiting, not stuck.
`in_flight_tool` is the oldest parent call still running when several are.

**One-line text fields.** The only free text the reports token sees (besides `branch`, a slug
of the title shown only when it adds nothing to it). Each is one line (the first
line with content, leading markdown markers `#`, `-`, `*`, `>` and backticks and `**bold**`
stripped, whitespace collapsed), redacted before it is cut, with the server user's home directory shown
as `~`, and capped with a closing `…`:

| Field | Source | Cap |
|---|---|---|
| `title` | the `title` given at submit, else the first line of the description; null when both are empty | 80 |
| `progress_note` | the agent's latest assistant text: the parent session's for a single task, the running stage's for a lifecycle task (read from the stage transcript at each step mirror). Once the attempt ends it is the outcome: for a lifecycle that completes, waits on a person or fails, a line built from its return (where it stopped, the ask's kind, gate, review, how it merged); for a completed single task, the outcome of its final reply: the first one it labels (`Outcome: …`, `## Verdict: …`), else its first line of prose after a status header, else its first line. A lifecycle whose reviewers and QA state different test counts for one command on the approved head ends with `test counts differ (4307/4308)`. Stored on the task, so it stays after the task ends or waits. `progress_at`: when it was stored (ISO 8601) | 500 |
| `error_summary` | the task's error, only while `status` is `failed` or `cancelled`, else null. An error holding a Python traceback gives its last line (the exception) | 200 |
| `detail_summary` (attempt rows) | the attempt's detail, only when `outcome` is set and not `success`, else null; null too when the detail is JSON | 160 |
| `live.background_tasks[].description` (`/tasks/{id}`, `/activity`) | the description the session gave a background task (a Bash `description`, say): model-written | 160 |

`submitted_by` is who asked, as declared by the submitting client (not authenticated): the
`submitted_by` argument of `delegate_task` / `prompt_agent`, else the MCP client's `clientInfo.name`,
else `unknown`; lowercase, `[a-z0-9._-]`, at most 32 characters. Null on tasks created before
schema v12.

**`/tasks/{id}/attempts` rows**: `n`, `session_id`, `mode` (`first`, `resume`, `fresh`),
`started_at`, `ended_at`, `outcome` (`success`, `needs_human`, `cancelled_by_workflow`,
`rate_limited`, `transient`, `stage_failed`, `resume_refused`, `call_mismatch`,
`parent_violation`, `auth_failed`, `fatal`), `reason` (the kill reason, if killed),
`cost_usd`, `tokens`, the four token columns, `running_s`, `uncounted`,
`parent_overhead_tokens` (the attempt's tokens minus its stages', per model; null without a
per-model breakdown), `parent_overhead_estimated_cost_usd` (the attempt's cost minus its stages'
estimates), `detail_summary` (see **One-line text fields** above).

**`/tasks/{id}/stages` rows**: `label`, `stage`, `phase`, `status` (as the workflow reports it;
`interrupted` when still marked running while the task is not), `stage_agent`, `model`,
`started_count`, `cached`, `started_at`, `finished_at`, `duration_s`, `stage_tokens`,
`tool_calls`, `last_tool`, `billed_input_tokens`, `billed_output_tokens`,
`billed_cache_read_tokens`, `billed_cache_write_tokens`, `turns` (null: not measured),
`estimated_cost_usd`, `cost_basis` (`exact`, `allocated` or null).

**`/agents` rows**: `id`, `role`, `model`, `status` (`busy`/`idle` now: running a task or a
stage), `running_tasks` (now), `tasks_total` (tasks submitted to the agent, created in the
window), `stages_total` / `stage_tasks_total` (lifecycle stages the agent ran, and their distinct
tasks, of tasks created in the window), `running_stages` (now), `last_active_at` (the later of
its last task activity and its last stage start or finish); `agent=` matches the task's agent
for task figures and the stage's agent for stage figures; script stages (no agent) count for
no agent. MCP `get_agents` / `get_active_agents` count only submitted tasks as busy. `/agents/{id}` adds
`tasks_by_status`. **`/projects` rows**: `project`, `tasks_total` (created in the window),
`running` (now), `last_task_at`.

**`/activity` rows** (also the `progress` events of the stream): `task`, `agent`, `project`,
`kind`, `status`, `stage`, `stage_agent`, `stage_model`, `last_tool`, `last_activity_at`,
`cost_usd`, `tokens`, `waiting_on` (null while running; `human`, `rate_limit`, `backoff`,
`sweep`, `sweep_unconfirmed`), `since` (when the attempt started or the wait began),
`submitted_by`, `title`, `progress_note`, `progress_at` (as on `/tasks`), `in_flight_tool`,
`in_flight_since` (single tasks), `background_tasks` (as `live` on `/tasks/{id}`).

**`/events` rows** (also the `event` events of the stream): `id`, `at`, `task` (null for engine
events), `type`, `data`. The stream's `ready` event has data `{"after": <event id>}`. Types and
the `data` fields kept outside admin scope:

| Type | `data` outside admin |
|---|---|
| `submitted` | `agent`, `submitted_by` |
| `deduplicated` | `agent` |
| `attempt_started` | `n`, `mode`, `corrective`, `cause` (`answer`, `transient`, `corrective`, `stage_failed`, `rate_limited`, `rate_limited_fallback`, `fresh`; null on a first launch) |
| `spawned`, `auth_failed` | `n` |
| `attempt_finished` | `n`, `outcome`, `status`, `cost_usd`, `tokens` (the attempt's share) |
| `stage_started` | `label`, `agent_type`, `model`, `started_at` (epoch s): a new stage or a restart; never for a replay from cache. `agent_type` / `model` come from the stage's progress entry, else from its spawn-time meta (`agent-<id>.meta.json`); a script stage (setup, merge, interpret, verify) has `agent_type` `workflow-subagent`, as does its `stage_agent` on `/stages` and `/activity`; the `stage_agent` group-bys and `/agents` leave it out. Both are null when neither source is readable (and in events stored before this was added); `started_at` of a restart is null before its transcript is readable |
| `stage_finished` | `label`, `agent_type`, `model` (as `stage_started`), `status` (`completed`), `started_at`, `finished_at` (epoch s): a stage newly completed; never for a replay. A stage killed with its attempt has a `stage_started` and no `stage_finished` |
| `attempt_closed_at_boot` | `n`, `status`, `outcome`, `reason` |
| `retry_scheduled` | `n`, `why`, `at` (when due), `corrective`, `resumes`, `call_retries`, `stage_retries`, `rate_limit_waited_s` |
| `fresh_start` | `n`, `session_id`, `previous`, `previous_run_id`, `plan_pinned`, `dropped_answers`, `resumes`, `call_retries`, `stage_retries`, `rate_limit_waited_s` |
| `model_fallback` | `n`, `from_to` |
| `answered` | `k`, `label`, `mode`, `source` |
| `answer_not_applied` | `n`, `k` |
| `cancelled` | `from` |
| `permission_denied` | `tool` |
| `boot_recovered` | `n`, `process`, `action` |
| `cancel`, `stall`, `timeout`, `call_mismatch`, `second_workflow_call`, `parent_tool_violation`, `parent_tool_after_completion`, `exit_after_completion`, `workflow_call_after_completion` (kills) | `n`, `after_s`, `running_s`, `idle_s`, `limit_s`, `tool` |
| `kill_rerequested` | `n`, `reason`, `given_up` |
| `kill_skipped` | `reason` |
| `kill_unconfirmed` | `tries` |
| `run_started`, `run_archived`, `plan_unpinned` | `run_id` |
| `plan_pinned` | `label`, `run_id` |
| `sweep` | `policy`, `trigger`, `survivors_unconfirmed` |
| `sweep_requeued` | `next_attempt_at`, `streak` |
| `sweep_unconfirmed` | `trigger`, `streak` |
| `similar_active_task` | `similar` |
| `agents_reloaded` | `changed` |
| `workflow_script_failed` | `status` |
| `agents_reload_failed`, `engine_error`, `invalid_workflow_return`, `kill_skipped_no_start_time`, `launch_failed`, `lifecycle_prepared`, `spawn_failed`, `sweep_survivors` | none (`{}`) |

**Content**: `/agents/{id}/prompt` `{"id", "model", "effort", "tools", "disallowed_tools",
"system_prompt"}`; `/tasks/{id}/prompts` `{"task", "description", "input_context", "args",
"workflow_script", "agents": [{"n", "definitions"}], "stages": [{"label", "prompt_preview",
"prompt"}]}`; `/stages/{label}/result` `{"label", "result_preview", "result", "files_changed",
"paths_unreviewed", "claims_unverified"}`
(`files_changed`: `[{"status", "path"}]` from the server's `git diff --name-status --no-renames`
between the worktree head recorded at the previous completed step and at this one: steps
completing together or in parallel share it, a merge or rebase lists everything the head moved
by; `[]` when the head did not move; null when not knowable, e.g. the first completed step;
`paths_unreviewed`, review stages only, a warning computed on read: the paths of the server's
`git diff --name-only --no-renames base...head` (head: the worktree head recorded when the step
completed, else the branch) without a `coverage` entry of the result that holds, i.e. `reviewed`
with transcript evidence (a `+++ b/<path>` diff header, git-quoted or not, in any tool result,
or a Read of `<worktree>/<path>`) or `skipped` with a reason for a path the branch did not
add (an added file, a new test in particular, is reviewed as code: skipping it is listed); `[]` when every path is covered; null for other
stages and when not knowable: no worktree, no stage transcript, a result without `coverage`);
`claims_unverified`, review and QA stages, a warning computed on read, never a gate: the entries
of the result's `checks` (`{command, result, source, evidence_path?, tests_executed?}`;
`result` `pass`, `fail` or `not_run`, a check that never executed) with
`source` `executed` or `cached` that the stage's own transcript does not back, each as
`{"command", "source", "reason"}` (`command` is the claim's own text; nothing else of the
transcript is exposed). An entry is backed when a Bash command of the transcript contains its
`command` (both whitespace-normalised, so an env prefix, a wrapper or extra arguments around it
still match) and has a result. `reason`: `no_matching_command` (no Bash command contains it; a
blank command never matches), `no_result` (such a command exists but none has a result yet),
`zero_tests` (a backed entry with `result` `pass` and `tests_executed` 0: a run that executed
no tests is not a pass; `tests_executed` absent or above 0, and a `fail` entry with 0, are not
listed). An entry is listed once, with the first reason that applies, in that order.
`reused` and `not_verified` entries are never listed; `[]` when every checked entry is backed,
or `checks` is empty; null for other stages and when not knowable (a result without a `checks`
list, no stage transcript). Limits: matching is by substring, so a paraphrased command is a
false warning; a matching command proves it ran, not that the stated `result` is right (a
failed command backs a `pass` claim: there is no result-mismatch reason, the transcript is not
read for pass or fail); claims written only in prose, outside `checks`, are not seen, only the
prompt and role wording cover them;
`/stages/{label}/transcript` `{"entries", "next_cursor", "done"}`; `/tasks/{id}/summary`
`{"task", "summary", "generated_at", "basis_at", "cached", "cost_usd", "tokens"}`.
