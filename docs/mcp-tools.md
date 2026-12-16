# MCP tools and task lifecycle

## MCP tools

The first five tools keep the parameters of the tools of the same name in [orcai-mcp](https://github.com/quieromas-ai/orcai-mcp) (another
MCP server for delegating work to Claude Code agents), so a caller written for it works
unchanged.

| Tool | Purpose |
|---|---|
| `delegate_task(agent, description, input_context?, priority=3, max_retries=0, submitted_by?, title?)` | Queue a task for an agent or a role alias; returns at once. |
| `check_task_status(task_id)` | Status, output, current stage, steps, resumes, question, cost, recovery state, attempts per launch mode, `kind`, `agent`, `branch`, and `live` (while running: last activity, the tool call in flight, the background tasks the session waits on). |
| `prompt_agent(agent, message, context?, wait=true, submitted_by?, title?)` | Ad-hoc single task, never deduplicated; `wait` blocks up to 300 s. |
| `get_agents(role?, status?)` | Configured agents, filtered by role or `idle`/`busy` (`busy`: running a task submitted to it; a lifecycle stage it runs inside another agent's task does not count, unlike `/api/v1/agents`). |
| `get_active_agents()` | Agents running a task, and the queue depth. |
| `answer_task(task_id, answer)` | Answer a lifecycle task in `needs_human`; it resumes in the same session. |
| `cancel_task(task_id)` | Cancel a queued, running or `needs_human` task. It is never resumed. |
| `list_tasks(status?, agent?, limit=20, cursor?, task?, project?, kind?, since?, until?)` | Tasks, newest first, paged by cursor. The filters match `GET /api/v1/tasks`. |
| `get_task_logs(task_id, source?, cursor?, limit=200, full=false, tail=false)` | Page through a task's logs, oldest first; `tail=true` (no cursor) returns the newest entries and a cursor that follows what comes after. A line over `DIOXIDE_LOG_LINE_CHARS` (2,000) is cut with a `…[truncated N chars]` marker unless `full=true`. |
| `get_task_debug(task_id)` | Attempts, steps, the workflow call, launch details, timeline, bundle URL. |

`list_tasks` filters: `task` is one task id, `project` the task's project directory, `kind` is
`single` or `lifecycle`, `since` (inclusive) and `until` (exclusive) bound the creation time as ISO
8601 or epoch seconds. An empty value means no filter. A bad `status`, `kind` or time, or `since`
after `until`, returns `{"error": "..."}` instead of a list.

`submitted_by` and `title` are dioxide's additions to `delegate_task` and `prompt_agent`, both
optional. `submitted_by` says who asked (lowercase `[a-z0-9._-]`, at most 32 characters); without
a valid one dioxide records the MCP client's `clientInfo.name`, else `unknown`. It is declared,
not authenticated. `title` is a one-line name for the task; without it reports show the first
line of the description. Both appear in the reporting API
([reference](reporting-api-reference.md)).

`priority` runs from 1 (lowest) to 5 (highest). `max_retries` adds resumes to the task's budget;
a retry is always a resume of the same task, never a new task.

`input_context` keys that dioxide reads:

| Key | Meaning |
|---|---|
| `project_dir` | The git repo to work in. Defaults to `default_project_dir`. Fixed at submit. |
| `base_branch` | The branch to merge into. Lifecycle default: the local branch origin/HEAD points at, else `main`, else `master` (a submit without any of them is refused); never the checked-out branch, which may be unrelated work. A single task records the branch it runs on. |
| `plan_gate` | `true` asks for plan approval before setup. Off by default. |
| `approved_plan` | A plan to pin: the `plan` stage is skipped. |
| `merge_strategy` | Lifecycle only: `squash`, `pr` or `none`; overrides the `merge_strategy` setting for this task. `none` skips the merge stage: the base branch is never moved, and the result carries `merged: false` and the QA-approved head as `approved_head`. |
| `continue_task` | Single tasks only (`delegate_task` or `prompt_agent` `context`): an earlier single task of the same agent and project directory that has ended. The new task starts as a fork of its session: the earlier conversation as context, under a new session id, so a follow-up consult need not paste the earlier answer. Refused when Claude Code no longer has that session (it cleans up old sessions). |
| `merge_subject` | Lifecycle only: the merge commit message (or PR title and body), used verbatim; no stage writes one. First line non-empty, at most 4096 characters. |

The whole description and `input_context` are written to the task's read-only brief, which the
stages read.

## Task lifecycle and asks

Statuses: `queued` → `running` → `completed`, `failed` or `cancelled`, plus `needs_human`.

A lifecycle task enters `needs_human` in two ways:

- **Gate asks**: plan approval (with `plan_gate`), review or QA rounds exhausted, or a merge
  that `merge.sh` refused (for example a conflict or a base that kept moving).
- **Stage asks**: any agent stage can return a question.

The question is in `check_task_status` (`question`, and `output.text` starts with
`NEEDS_HUMAN:`). Answer with `answer_task`; an answer is at most 64 KiB. The task resumes the
same Claude session and workflow run. Finished stages replay from Claude's workflow cache. For
a gate ask, an `interpret` step reads your answer and decides to continue, amend (re-plan with
your changes) or abort. For a stage ask, that stage runs again with your answer.

Only lifecycle tasks ask. A single task never enters `needs_human`: it ends `completed`,
`failed` or `cancelled`. `answer_task` on a task that is not waiting returns an error and
changes nothing.
