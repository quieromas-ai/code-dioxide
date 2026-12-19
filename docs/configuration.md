# Configuration

## Configuration

Settings are `DIOXIDE_*` environment variables, read from the process environment and from
`<home>/.env`; the process environment wins. `DIOXIDE_HOME` is read from the process
environment only, because it locates the `.env`; a `DIOXIDE_HOME` line in `<home>/.env` stops
the server at startup with an error naming the file. List and object settings take JSON;
`sweep_exempt` takes a comma-separated list. Settings are read at startup: restart the server
after a change.

| Setting | Default | Meaning |
|---|---|---|
| `DIOXIDE_HOME` | `~/.code-dioxide` | Home dir: `.env`, `agents/`, `roles.yaml`, optional `projects.yaml` and `mcp.json`, `data/`, `worktrees/`. |
| `DIOXIDE_HOST` / `DIOXIDE_PORT` | `127.0.0.1` / `8500` | Bind address. |
| `DIOXIDE_AUTH_TOKEN` | none | Bearer token; required unless `auth_disabled`. |
| `DIOXIDE_AUTH_DISABLED` | `false` | Turn authentication off (local development only). |
| `DIOXIDE_REPORTS_TOKEN` | unset | Read-only token for numbers, ids, names and four one-line text fields (see [Reporting API](reporting-api.md)). Must differ from the other tokens. |
| `DIOXIDE_CONTENT_TOKEN` | unset | Read-only token for numbers and redacted text (see [Reporting API](reporting-api.md)). Must differ from the other tokens. |
| `DIOXIDE_TRUST_LOOPBACK` | `false` | Accept loopback requests without a token (see [Security model](security-model.md)). |
| `DIOXIDE_ALLOWED_HOSTS` | `[]` | Extra `Host` values the MCP endpoint accepts (needed behind a proxy or tunnel). |
| `DIOXIDE_TUNNEL_HOST` / `DIOXIDE_TUNNEL_PORT` | `127.0.0.1` / `0` (off) | Optional (off by default) second listener for Cloudflare Tunnel traffic, one proposed way to reach the server from outside (see [Security model](security-model.md#cloudflare-tunnel--access)). Needs the three `DIOXIDE_CF_ACCESS_*` settings and `DIOXIDE_ALLOWED_HOSTS`; must differ from `DIOXIDE_PORT`; refused with `auth_disabled`. |
| `DIOXIDE_CF_ACCESS_TEAM_DOMAIN` | unset | `https://<team>.cloudflareaccess.com`. |
| `DIOXIDE_CF_ACCESS_AUD` | unset | The Access application's AUD tag. |
| `DIOXIDE_CF_ACCESS_COMMON_NAME` | unset | The Access service token's client id. |
| `DIOXIDE_CLAUDE_BIN` | `claude` | The Claude Code binary. |
| `DIOXIDE_PARENT_MODEL` | unset | `--model` for the lifecycle parent session. |
| `DIOXIDE_PARENT_EFFORT` | unset | `--effort` for the lifecycle parent: `low`, `medium`, `high`, `xhigh`, `max`. |
| `DIOXIDE_SCRIPT_MODEL` | unset (parent's model) | Model of the role-less `setup`, `merge`, `verify-*` and `interpret-*` stages. Unset: they run on the parent's model, and the server logs a hint at start. |
| `DIOXIDE_PLAN_AMEND_MODEL` | unset (planner role's model) | Model of the `plan` stage on an amend: a re-plan after the first plan (a plan-gate amend, or an amend at a rounds-exhausted or merge-blocked gate; with a pinned plan, every plan call). The first plan, and every plan round when unset, run on the planner role's model. Empty is refused at start. See [Orchestrator model](#orchestrator-model). |
| `DIOXIDE_DEFAULT_PROJECT_DIR` | unset | Repo used when `input_context` has no `project_dir`. |
| `DIOXIDE_CLAUDE_HOME` | `~/.claude` | Where Claude Code keeps sessions (read for live step logs). |
| `DIOXIDE_EXTRA_PATH` | `[]` | Prepended to every session's `PATH` and to the `service install` `PATH`. |
| `DIOXIDE_MAX_CONCURRENT_TASKS` | `3` | Tasks running at once (a running summary holds a slot too). |
| `DIOXIDE_SUMMARIES` | `false` | Serve `GET /api/v1/tasks/{id}/summary` (one `claude -p` run per summary). |
| `DIOXIDE_SUMMARY_MODEL` | `haiku` | Model of the summary runs. |
| `DIOXIDE_SUMMARY_MIN_INTERVAL_S` | `300` | A summary younger than this is served from the cache even if the task moved on. |
| `DIOXIDE_TASK_QUEUE_SIZE` | `20` | Queued tasks accepted before `delegate_task` rejects. |
| `DIOXIDE_DEDUPE_WINDOW_S` | `900` | How long a completed task still absorbs an identical delegation. |
| `DIOXIDE_STALL_TIMEOUT_S` | `2700` | No activity for this long: the attempt is killed and resumed. |
| `DIOXIDE_TASK_TIMEOUT_S` | `21600` | Total running time of a task; over it, the task fails. |
| `DIOXIDE_MAX_RESUMES` | `3` | Resumes per task, across its whole life. |
| `DIOXIDE_RATE_LIMIT_DEFAULT_WAIT_S` | `900` | Wait when a rate limit gives no reset time. |
| `DIOXIDE_RATE_LIMIT_MAX_WAIT_S` | `86400` | Total rate-limit wait per task. |
| `DIOXIDE_COST_RATIOS` | `{}` | Per-model token-class weights for the per-stage cost estimate, keyed by model id prefix (longest wins): `input`, `output`, `cache_read`, `cache_write_5m`, `cache_write_1h`, `parent_cache_write`, each > 0, relative to base input. Unset keys use the defaults (1, 5, 0.1, 1.25, 2, 2). Opus 5.5 list prices: `{"claude-opus-5-5":{"cache_read":0.05}}`. See **Stage cost** in [Reporting API](reporting-api.md). |
| `DIOXIDE_MODEL_FALLBACK` | `{}` (off) | Agent models to swap once when a task hits a rate limit, e.g. `{"fable":"opus"}`; see [Model fallback](#model-fallback). |
| `DIOXIDE_CALL_MISMATCH_RETRIES` | `2` | Corrective resumes when the parent miscalls the workflow. |
| `DIOXIDE_REVIEW_ROUNDS` / `DIOXIDE_QA_ROUNDS` | `3` / `3` | Fix rounds before asking a human. |
| `DIOXIDE_MERGE_STRATEGY` | `squash` | `squash` (local commit on base, no push) or `pr` (push and `gh pr create`). A task can override it with `input_context.merge_strategy`, which also accepts `none` (no merge stage; see [MCP tools](mcp-tools.md)). The base is `input_context.base_branch`, else the repo's default branch (origin/HEAD's, `main` or `master`), never the checkout. |
| `DIOXIDE_LOG_LINE_CHARS` | `2000` | `get_task_logs`: a longer line is served cut, with a `…[truncated N chars]` marker, unless `full=true`. |
| `DIOXIDE_RUN_RETENTION_DAYS` | `90` | Run stores of tasks that ended longer ago are deleted; `0` keeps all. |
| `DIOXIDE_SWEEP_EXEMPT` | empty | Command names a sweep (killing a task's leftover processes) never kills; see [Process policy](reliability.md#process-policy). |
| `DIOXIDE_REDACT_ENV_FILES` | `[]` | Extra `.env` files whose values are masked in everything served. |
| `DIOXIDE_CHILD_ENV_FILE` | `<home>/child.env` if present at start | Variables added to every session's environment: credentials (see [Credentials](credentials.md)). |
| `DIOXIDE_EXTRA_SETTINGS` | `{}` | Claude Code settings passed verbatim to every session with `--settings`. |
| `DIOXIDE_MCP_CONFIG_PATH` | `<home>/mcp.json` if present | MCP servers available to sessions. |
| `DIOXIDE_MCP_EXCLUDE` | `["dioxide"]` | Server names removed from that config. |

Less common settings (watchdog interval, backoff, log page sizes) are listed with their
defaults in `src/config.py`.

Sessions run with `--strict-mcp-config`: they see only the servers in your `mcp.json`, minus
`mcp_exclude`, and none of your other MCP servers. Keep dioxide itself (and any other
orchestrator) out of that list so a stage cannot start new work.

### Orchestrator model

The lifecycle parent session drives the whole workflow and needs a capable model with a large
context window. Use Opus or Fable at low to medium effort (`DIOXIDE_PARENT_MODEL`,
`DIOXIDE_PARENT_EFFORT`). Stage models come from each agent's frontmatter, so stages can use
cheaper models. The `setup` and `merge` stages only run a fixed script, and the
`interpret-<ask>-<k>` stages only classify a human answer at a gate; set
`DIOXIDE_SCRIPT_MODEL` to a cheap model (for example `haiku`) for them. Unset, they run on the
parent's model (often Opus): there is no automatic switch to a cheaper one. `parent_model` is
never applied to single tasks, so a single task runs on its agent's model.

An amend re-plan is a revision, not a new research pass: the planner gets its previous plan and
the human guidance, keeps the steps the guidance does not affect and re-inspects only the files
it touches. This holds at all three amend gates (plan approval, rounds exhausted, merge
blocked); with a pinned plan and no in-run plan, the prompt points at the pinned `plan.json`
instead. An amend still needs source checks, so it keeps the planner role; to run it on a
cheaper model, set `DIOXIDE_PLAN_AMEND_MODEL`. It applies to every plan call after the first
plan: a call that has a previous plan, and any plan call of a run with a pinned plan (the pinned
plan is its first plan, so every re-plan is an amend, though there is no previous plan to hand
over). The first plan never takes it. Unset, no `model` option is passed on any plan round. The
setting is frozen into a task's args at its first
launch, like `DIOXIDE_SCRIPT_MODEL`.

Gate answers (plan approval, review/QA rounds exhausted, merge blocked) are classified by an
`interpret-<ask>-<k>` stage as `continue`, `amend`, `abort` or `unclear`. `unclear` asks the
human again at the same gate, with a note; only `abort` cancels the task; a stage that returns
no result fails (`stage_failed`), as any stage does. A task runs the workflow copied into its
run directory at its first launch, so a task paused across an upgrade keeps its earlier gate
behaviour and resumes from its cache unchanged.

### Model fallback

A usage limit is per model: when one model is limited, a task whose agents use it would wait for
the reset even though another model is available. `DIOXIDE_MODEL_FALLBACK` is your policy for
that case, a JSON object from model to replacement, matched exactly against the `model` the agent
files give (for example `{"fable":"opus"}`). dioxide never picks a model itself; the default `{}`
turns the fallback off.

On the first rate limit of a task whose rendered agents use a mapped model, the task resumes the
same session and workflow run after `rate_limit_min_wait_s` instead of waiting for the reset; the
wait is not charged to the rate-limit wait budget. From then on every attempt of that task runs
with an agents file whose mapped models are replaced (event `model_fallback` with `from_to`, and
`retry_scheduled` with `why: rate_limited_fallback`). It happens once per task: a later rate limit
waits for the reset as usual. Steps that already completed replay from the run's cache: the agent
model is not part of a step's cache key, so only steps that had not finished run on the new
model; a stage that hit the limit has no journaled result, so it re-runs on the new model.
The parent session's model (`DIOXIDE_PARENT_MODEL`) and `DIOXIDE_SCRIPT_MODEL` are not
swapped: they are part of the launch and of the run's args, which a resume must keep identical.
dioxide does not tell which model hit the limit; the fallback applies whenever a mapped model is
in use.

### Commit attribution and MCP permissions

Stage sessions follow your Claude Code settings, including commit attribution: unless your
settings turn it off, commits made by stages get Claude Code's attribution trailer. To turn it
off for dioxide's sessions only, and to allow the tools of an MCP server from your `mcp.json`,
put this in `<home>/.env`:

```sh
DIOXIDE_EXTRA_SETTINGS='{"attribution":{"commit":"","pr":""},"permissions":{"allow":["mcp__<server>__*"]}}'
```

MCP tool calls need an allow rule like this even when the server is configured; a denied call
does not fail the stage, it shows up as a `permission_denied` event in `get_task_debug`.
`examples/settings.json` is a starter permission allowlist. dioxide does not read it: merge it
into your Claude Code settings or into `DIOXIDE_EXTRA_SETTINGS`. The `.env` that `dioxide init`
writes carries a commented `DIOXIDE_EXTRA_SETTINGS` example.

## roles.yaml

Workflows refer to roles, not agent names. `<home>/roles.yaml` maps roles to agent slugs (the
file names in `<home>/agents/`):

```yaml
planner: planner
implementer: implementer
reviewers: [reviewer]          # one or more; run in parallel each review round
qa: qa
deployer: deployer             # optional; without it the deploy stage never runs
lifecycle_agent: coordinator   # delegating to this agent runs the lifecycle workflow
aliases: {}                    # e.g. {feature: coordinator}; an alias must not shadow an agent slug
branch_template: "dioxide/{slug}-{id8}"   # must contain {id8}; {slug}: kebab of the title (given, else the description's first line), at most 40 chars, whole words
```

Every named agent must exist. Give `lifecycle_agent` an agent of its own (the example ships
`coordinator`): a lifecycle run does not use its prompt or model, so sharing it with a role only
makes that agent show two roles. Without `roles.yaml`, every task is a single task.

Agent edits (`<home>/agents/*.md`, `roles.yaml`) apply to the next attempt; an edit to
`projects.yaml` applies to tasks submitted after the edit. No restart. Files are re-read before a launch when one changed; an invalid edit keeps the last good
registry (event `agents_reload_failed`, a global event). A reloaded `roles.yaml` applies to
lifecycle tasks not yet prepared; a prepared lifecycle keeps its roles, since its args are fixed
at the first launch.
Each attempt runs with its own `attempt-<n>.agents.json` in its run dir.

Delegating to `lifecycle_agent` (directly or through an alias) always runs the full lifecycle;
this is by design. To run that agent alone as a single task, use `prompt_agent`.

Agent files are Claude Code agent definitions: Markdown with YAML frontmatter. dioxide accepts
the keys `name`, `description`, `model`, `effort`, `tools`, `disallowedTools`, `skills`,
`mcpServers` and `memory` (snake_case spellings are accepted as aliases) and rejects any other
key at startup, because Claude Code silently ignores unknown keys.

## projects.yaml

`<home>/projects.yaml` (optional, beside `roles.yaml`) declares one verify command per project.
It lives in the dioxide home, never in a target repo, so a task branch cannot change its own
gate:

```yaml
projects:
  /absolute/path/to/project:
    verify: "make check"       # one shell command, run with `bash -c` in the task worktree
```

- The key is the absolute project path. It is matched exactly against the task's project dir
  (`project_dir`, else `default_project_dir`) after both are resolved (symlinks, `..`): no
  globbing, no parent lookup. `verify` is the only key. A relative key, an unknown key or an
  empty command is refused like an invalid `roles.yaml`: at startup the server does not start;
  at a hot reload the last good registry stays (event `agents_reload_failed`).
- No file, or no entry for the project: the project is undeclared and the lifecycle runs
  without a verify stage.
- The command is resolved when a lifecycle task is submitted and frozen as the read-only file
  `<run>/inputs/verify-command`; an edit applies to tasks submitted after it. It reaches the
  script by file path, never through prompt text.

For a declared project the lifecycle runs a script stage, `verify-r<n>` (review loop) or
`verify-qa-r<n>` (QA loop), at the start of every review and QA round. It runs
`workflows/stage/verify.sh`, which writes the command's output to
`<run>/out/evidence/<label>/verify.log` and its result to `result.json` beside it
(`{head_sha, tree_clean, command, command_exit_code, log_path, duration_s, mode}`). A green
result for the same head on a clean tree is reused (`mode: reused`, no new run), so the command
runs once per head; a red result is never reused. Any non-zero exit is red: the round fails
without calling the reviewers or QA and goes to a fix round, using one round of that loop's
budget. The review and QA prompts name the log as evidence they may reuse; QA records how it
verified the head in `verification.mode` (`executed`, `cached`, `reused` or `none`).

The command must:

- finish in under 10 minutes (the stage runs it in the foreground with the Bash tool's
  600000 ms maximum timeout);
- fail (exit non-zero) when it runs or collects zero tests: a run that executed no tests is not
  a pass, and only the command itself can tell. Long end-to-end suites stay with the QA agent;
- leave no untracked, non-ignored files in the worktree (build output belongs in `.gitignore`):
  otherwise the next verify on the same head sees a dirty tree and does not reuse the result.
