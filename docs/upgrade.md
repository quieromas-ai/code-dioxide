# Upgrade and rollback

Releases and their breaking changes are listed in [CHANGELOG.md](../CHANGELOG.md).

The database (`<home>/data/dioxide.db`, home from `DIOXIDE_HOME`) carries a schema version
(9 in 0.1.0, 11 in 0.2.0 and 0.2.1). Newer code migrates an older database when it starts;
older code refuses a newer database with "upgrade code-dioxide".

To upgrade: stop the service (`dioxide service uninstall`, or stop `dioxide up`), copy
`<home>/data/dioxide.db`, install the new version and start it again.

To roll back: stop the service, put back the copy you made before upgrading, and start the old
version. Without a copy there is no supported way back: tasks recorded by the newer version may
use tables and columns the old one does not know.

0.1.0 to 0.2.0: the migration adds columns and a table (`tasks.resume_cause`, `steps` billed
usage and `files_changed_json`, `step_models`); existing rows keep their data and the new
figures start with the stages measured after the upgrade. A lifecycle task paused across the
upgrade keeps running the workflow copied at its first launch.

0.2.0 to 0.2.1: no schema change; the database needs no migration.

- Result fields: review stages now require `coverage`, review and QA stages require `checks`, and
  QA stages require `verification` in their result. This applies to new runs only: a run keeps
  the `script/` copy frozen at its first launch, so a task in flight across the upgrade keeps the
  old result shape.
- Optional host files and settings, all off by default: `<home>/projects.yaml` (a `verify`
  command per project path, which adds the verify stage to new runs of declared projects) and
  `DIOXIDE_PLAN_AMEND_MODEL` (the model of plan amends).
- Events: `stage_started` / `stage_finished` of script stages now carry
  `agent_type: "workflow-subagent"` where they carried null. A consumer that selects script
  stages with `agent_type IS NULL` must switch to the new value; events already stored keep their
  nulls.
- Role files: the workflow prompts carry the new result contract, so custom role files
  (`<home>/agents/*.md`) need no change to work. The shipped `examples/agents/reviewer.md` and
  `qa.md` gained review-method and evidence wording; copy it into your own role files if you want
  it. Role file edits apply to the next attempt.
- MCP `list_tasks` now returns `{"error": ...}` for an unknown `status`, `kind` or time instead of
  an empty list.

0.2.1 to the next release (schema 12): the migration adds `tasks.submitted_by`, `title`,
`progress_note` and `progress_at`; existing tasks keep null in all four (reports derive their
title from the description).
