# Changelog

All notable changes to code-dioxide. The format follows
[Keep a Changelog](https://keepachangelog.com/en/1.1.0/); versions follow
[Semantic Versioning](https://semver.org/) (0.x: a minor release may break).

## Unreleased

### Added

- Who asked and titles: MCP `delegate_task` and `prompt_agent` take optional `submitted_by` and
  `title`. Without a valid `submitted_by` the MCP client's `clientInfo.name` is recorded, else
  `unknown`. Schema v12 (`tasks.submitted_by`, `title`, `progress_note`, `progress_at`).
- Reporting API: `/tasks` rows and `/tasks/{id}` add `submitted_by`, `title`, `progress_note`,
  `progress_at` and `error_summary`; `/activity` rows add the first four; `/tasks/{id}/attempts`
  rows add `detail_summary`; the `submitted` event carries `submitted_by`; `/tasks` and
  `/activity` take a `submitted_by` filter (comma list, `none` for unrecorded).
- Lifecycle `input_context.merge_strategy` (`squash`, `pr` or `none`) overrides the setting per
  task; `none` skips the merge stage and never moves the base branch (result: `merged: false`,
  `approved_head`). `input_context.merge_subject` gives the merge commit message, used verbatim.
- `check_task_status` and reporting `/tasks/{id}` add `kind`, `agent`, `branch` and `live` (last
  activity, the parent tool call in flight, the session's running background tasks); `/activity`
  rows add `in_flight_tool`, `in_flight_since` and `background_tasks`. A session that ended its turn
  while a background task runs is waiting, not stuck: `live.background_tasks` says on what.
- Single tasks take `input_context.continue_task` (an ended single task of the same agent and
  project): the new task starts as a fork of that task's session (`claude --resume <earlier>
  --fork-session --session-id <new>`), so a follow-up consult keeps the earlier context.
- `get_task_logs` / `GET /api/v1/tasks/{id}/logs` take `tail`: the newest entries of the log
  (pages otherwise run oldest first, so a long log's first page showed only its start).

- Lifecycle result `test_count_mismatches` (`[{command, counts: {stage: n}}]`, only when there is
  one): reviewers and QA stated different `tests_executed` for the same command on the approved
  head. A flag for the reader (also in the final `progress_note`), never a gate.

### Changed

- Lifecycle base branch: without `input_context.base_branch` a lifecycle now merges into the
  repository's default branch (the local branch origin/HEAD points at, else `main`, else
  `master`; a submit with none of them is refused) instead of the branch checked out at submit,
  which could be unrelated work that the merge then moved. Single tasks still record their
  checked-out branch.
- `get_task_logs`: a line longer than `log_line_chars` (default 2,000) is served cut unless
  `full=true`, so one long stage result no longer ends the first page after a few entries.
- A finished task's `progress_note` is its outcome, not a mid-run line: a lifecycle that
  completes, waits on a person or fails names where it stopped (and the ask's kind, the gate,
  the review and how it merged); a completed single task's note is the outcome of its final
  reply: the one it labels (`Outcome: …`, `## Verdict`), else its first line of prose after a
  status header. Never its last line, often a footer. One-line text fields lose `**bold**`
  markers and a leading code span's closing backtick, not only the opening ones.
- Branch slugs are cut at a word's end (`…-export`, not `…-export-roun`).
- Reporting `/tasks/{id}/stages` and `/activity`: a script stage (setup, merge, verify, interpret)
  names `workflow-subagent` as its `stage_agent` instead of null.
- Reports token: it now sees four one-line text fields (`title`, `progress_note`,
  `error_summary`, `detail_summary`), each redacted and capped; before, it saw no free text. A task's
  title defaults to the first line of its description, so that line is visible to holders of
  `DIOXIDE_REPORTS_TOKEN`.

### Fixed

- A running lifecycle's `tokens_used` (and the running stage's `billed_*_tokens`, `turns`) grows
  while a stage runs; it stood still until the stage ended.
- A lifecycle stage has its final `stage_tokens` and `tool_calls` as soon as it is `completed`
  (they were null, or the last running reading, until the whole workflow ended), and the end of
  the workflow does not revise them.
- Merge stage: a branch that carries commits of another line of work (a commit of
  `<base>..<branch>` that another local branch or remote-tracking ref also has, e.g. after a
  stage reset the worktree onto `origin/main`) is refused (`needs_human`) by both strategies:
  the squash would have bundled those commits under the task's subject. A ref that holds the
  task's tip (a stacked branch, a review checkout, a PR-head ref) does not count.
- Reporting `/tasks/{id}` shows the `branch` of a title cut at the 80-character cap when the
  branch is the slug of the shown part (it was null for every long title).
- Reporting `/tasks/{id}`: a lifecycle's `output` adds `result` (status, stage, gate, review,
  `merge_sha`, `merged`, `approved_head`; `branch` under the task's rule).
- A running lifecycle's `tokens_used` counts the billed tokens of its stages (it was
  null until the parent ended); its `cost_usd` is null until then (it read 0.0).
- Step rows: a finished stage keeps its last real tool, not the closing `StructuredOutput`; a
  stage no transcript measures (setup, merge) has a `duration_s` while running and once done.
- The implement and fix stages are told to keep command logs (test runs, device or UI flows)
  under the run's evidence dir instead of `/tmp`, and QA to read them before recording `not_run`.
- `cost_complete` is false while a task runs (`check_task_status`, `/tasks`): the running
  attempt's spend is not final.
- `progress_note` cap 160 → 500 characters (one line, redacted): a status line such
  as a pre-flight summary was cut mid-word with no way to read the rest.
- Review and QA `checks[].result` accepts `not_run` (a check that never executed, e.g. no
  device), and the stages are told to use it with `source: not_verified`; before, an unrun check
  could only be recorded as `fail`.
- Running lifecycle stages had no `tool_calls`, `last_tool`, `stage_tokens`, `duration_s` or
  `last_progress_at` (the workflow reports them only at the end): they are now read from the
  stage's live transcript while it runs (`/tasks/{id}/stages`, `/activity`).
- Lifecycle branch names are built from the task's title (the `title` given at submit, else the
  description's first line), so a branch carries nothing more of the description.
- Merge stage subject: the prompt no longer points at the log of the repo's checked-out branch
  (it may be unrelated work, whose top subject was copied); it names the brief, the branch's own
  commits and the base branch's log. `merge.sh` refuses (needs_human) a subject equal to one of
  the last 50 commits of the base or of the checked-out HEAD that is not one of the branch's own
  (not for a caller-given subject); a rewrite after such a refusal is told the reason. The merge
  prompt changed, so a run resumed across the upgrade re-runs a finished merge stage (squash
  finds its note and returns the same commit; pr reuses the open pull request). The review and
  QA prompts and the `checks` schema changed too (`not_run`), so their finished stages re-run as
  well on such a resume.

## 0.2.1 - 2026-11-29

### Changed

- Version: `src/__init__.py` `__version__` is the single source of the version; the build reads it
  and both OpenAPI `info.version` and MCP `serverInfo.version` advertise it (before, both said
  0.1.0).
- MCP `list_tasks`: a bad `status`, `kind` or time, or `since` after `until`, now returns
  `{"error": ...}`; before, an unknown `status` returned an empty list.
- Lifecycle plan amends (tasks first launched on this release): an amend re-plan prompt asks the
  planner to revise its previous plan, keep the unaffected steps and acceptance criteria and
  re-inspect only what the guidance touches, instead of repeating the full research instruction.
  The previous plan is now passed on all three amend paths (plan approval, rounds exhausted,
  merge blocked); the last two re-planned without it. With a pinned plan and no in-run plan the
  existing "revise `plan.json`" sentence is kept. The first plan's prompt is unchanged. Runs keep
  their frozen script copy, so tasks already in flight are unaffected.
- Lifecycle review stages (tasks first launched on this release): the reviewer lists paths with
  `git diff --name-only base...branch`, may not narrow the diff by pathspec, and reviews added
  files (new tests included) as code. The review result requires
  `coverage: [{path, status: reviewed|skipped, reason?}]`, one entry per listed path (a skip
  needs a reason). Runs keep their frozen script copy, so tasks already in flight are
  unaffected.
- Lifecycle review and QA stages (tasks first launched on this release): the result requires
  `checks: [{command, result: pass|fail, source: executed|cached|reused|not_verified,
  evidence_path?, tests_executed?}]` (an empty list is valid), and the prompts tell the stage to
  record every test or linter result it mentions there, with the command as run. Runs keep their
  frozen script copy, so tasks already in flight are unaffected.
- Lifecycle QA stages (tasks first launched on this release): the result requires
  `verification: {mode: executed|cached|reused|none, command, log_path}`, how QA obtained the
  head's test verification (`reused` covers the verify log and any other same-sha evidence;
  `log_path` names the source). Separate from `checks`.
- Role files: the workflow prompts carry the new result contract, so custom role files need no
  change to work. The shipped `examples/agents/reviewer.md` and `qa.md` gained review-method and
  evidence wording; copy it into your own role files if you want it.

### Added

- MCP `list_tasks`: optional `task`, `project`, `kind`, `since`, `until`, the same filters as
  `GET /api/v1/tasks`, validated by the same parser. An empty value means no filter. Calls with
  the old four arguments are unchanged.
- `DIOXIDE_PLAN_AMEND_MODEL` (optional, unset by default): the model of the `plan` stage on an
  amend, that is any plan call after the first plan (with a pinned plan every plan call, though
  it has no previous plan to hand over). Unset: no `model` option on any plan round, the planner
  role's model as before. An empty value is refused at start, as for `DIOXIDE_SCRIPT_MODEL`.
  Frozen into the run's args only when set, so tasks already in flight are unaffected.
- Orchestrator verify stage. `<home>/projects.yaml` (optional, beside `roles.yaml`) declares one
  `verify` command per absolute project path; it is validated and reloaded with `roles.yaml`
  (an invalid file fails the start or keeps the last good registry at a hot reload). A lifecycle
  task of a declared project freezes the command as `<run>/inputs/verify-command` at submit and
  gets the lifecycle arg `verify_command` (its path) at the first launch. The workflow then runs
  the script stage `verify-r<n>` / `verify-qa-r<n>` (`workflows/stage/verify.sh`) first in every
  review and QA round: the log and result go to `<run>/out/evidence/<label>/`, a green result
  for the same head on a clean tree is reused, a red one never. Any non-zero exit is red: the
  round fails without calling the reviewers or QA and goes to a fix round (one round of the
  budget; `rounds_exhausted` when spent). Undeclared projects, and args frozen before this
  release, run no verify stage. The command must finish in under 10 minutes and fail on an
  empty test selection (see docs/configuration.md).
- `GET /api/v1/tasks/{id}/stages/{label}/result`: `paths_unreviewed` for review stages, the
  changed paths that the declared `coverage` and the stage transcript (a `+++ b/<path>` diff
  header or a Read of the file) do not show as reviewed; a file the branch added counts as
  unreviewed when skipped. A warning, computed on read; null when not knowable.
- `GET /api/v1/tasks/{id}/stages/{label}/result`: `claims_unverified` for review and QA stages,
  the `checks` entries marked `executed` or `cached` that no finished Bash command of the stage
  transcript contains (`[{command, source, reason: no_matching_command|no_result}]`); `reused`
  and `not_verified` entries are never listed. A warning, never a gate; null when not knowable.
- `claims_unverified` reason `zero_tests`: a backed `executed` or `cached` `checks` entry with
  `result: pass` and `tests_executed: 0`. Absent or positive `tests_executed` and a `fail` entry
  are not listed; an entry with several problems is listed once, with the first reason. The
  review and QA prompts say a run that executed zero tests is not a pass (fix the invocation and
  re-run, or record `not_verified`) and ask for `tests_executed` when the runner prints a count.

### Fixed

- `stage_started` / `stage_finished` events carry `agent_type` and `model` from the stage's
  spawn-time meta (`agent-<id>.meta.json`) when the run's progress entry does not name them yet
  (progress numbers still come first). A role stage gets its role slug and model, in its step
  row as well. A script stage (setup, merge, interpret, verify) is labelled
  `agent_type: "workflow-subagent"` in events; its `steps.agent_type` stays null, so `/stages`
  `stage_agent`, the `stage_agent` group-bys and `/agents` gain no `workflow-subagent` row (its
  `model` is stored). A missing, unreadable or malformed meta file leaves the values null.
  Compat: a consumer that selected script stages with `agent_type IS NULL` on stage events must
  switch to `agent_type = 'workflow-subagent'`. Events already stored are not rewritten: they
  keep their nulls.

## 0.2.0 - 2026-11-28

### Breaking

- `GET /api/v1/tasks` refuses an unknown query parameter with 400 instead of ignoring it, and
  validates `status` (400 on an unknown value). A misspelled filter used to return unfiltered rows.
  An empty value (`?status=`) means no filter.
- Lifecycle gates (tasks first launched on this release): `interpret-*` stages run without a
  role on `DIOXIDE_SCRIPT_MODEL` instead of the planner role. With `DIOXIDE_SCRIPT_MODEL` unset
  they run on the parent session's model (often Opus) instead of the planner's, which can cost
  more: set `DIOXIDE_SCRIPT_MODEL` to a cheap model. `stage_agent` / `model` group-bys of those
  stages shift.
- `/api/v1/agents`: `last_active_at` includes the agent's lifecycle stage work (it can move
  later), and `status` is `busy` while one of its stages runs. New fields `stages_total`,
  `stage_tasks_total`, `running_stages`.
- `/api/v1/tasks/{id}/graph`: `next` edges join waves of time-overlapping steps instead of
  phase runs (fewer cross-phase edges; sequential steps of one phase are now linked); new edge
  kind `gate` (ask → its interpret stages). Node and edge id formats are unchanged.
- Database schema 9 → 11 on first start; 0.1.0 refuses the migrated database (see
  [Upgrade](docs/upgrade.md): back it up first).

### Added

- `GET /api/v1/tasks?task=<id>`: filter the list to one task.
- Gate classification `unclear`: the human is asked again at the same gate. A task keeps the
  workflow copied at its first launch, so tasks paused across the upgrade are unaffected.
- A start-up log line when `DIOXIDE_SCRIPT_MODEL` is unset.
- Per-stage billed usage (`billed_*_tokens`, `turns`) parsed server-side from stage transcripts,
  and `estimated_cost_usd` / `cost_basis` (the attempt's per-model cost split by token-class
  weights, `DIOXIDE_COST_RATIOS`) on `/tasks/{id}/stages` and `/metrics/stages`;
  `parent_overhead_tokens` / `parent_overhead_estimated_cost_usd` on `/tasks/{id}/attempts`.
- Events `stage_started` / `stage_finished` (on real step transitions, never for a replay from
  cache; visible to the reports token), and `cost_usd` / `tokens` on `attempt_finished`.
- `files_changed` on `/tasks/{id}/stages/{label}/result`: the server's `git diff --name-status`
  since the previous completed step. Schema v11 (`step_models`, new `steps` columns).
- `/metrics/reliability`: `resumes` split by cause (`answer_resumes`, `transient_resumes`,
  `corrective_resumes`, `stage_failed_resumes`, `rate_limit_resumes`, `unattributed_resumes`;
  they sum to `resumes`). Event `attempt_started` gains `cause`; `/tasks/{id}` gains
  `attempts_by_mode`. Schema v10 (`tasks.resume_cause`); older history derives the cause from
  its events.

### Changed

- Docs: reliability `resumes` (resumed launches, answers included) is not the recovery budget
  (`recovery.resumes` on a task).
