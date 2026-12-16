"""The reports-scope view of the existing task routes: an allowlist of fields per payload.

Keys not listed are dropped, so a field added to a payload later stays out of this scope until
someone lists it. What is listed carries ids, names, enum values, numbers and timestamps, plus four
one-line text fields derived under ``src.reports.textfields`` (``title``, ``progress_note``,
``error_summary``, and an attempt's ``detail_summary``): first line only, redacted, capped.
A task's ``branch`` is listed only when it is the branch template over the title text (the given
title, else the description's first line) and the title's shaping leaves it as is
(``branch_from_title``; else null): a slug of the title. A lifecycle's ``output`` adds
``result``: the return's status and stage and the result's ids, enum values and shas (its
branch under the same rule). Its ``live`` activity (tool names,
times, and background task descriptions one line, redacted, capped) is listed too. Full
descriptions, errors, output text, return values, questions and answers never reach a reports
caller.
"""

import re
from typing import Any

LIST_KEYS = ("tasks", "count", "next_cursor", "error", "status")
LIST_ROW_KEYS = (
    "task_id", "agent", "kind", "status", "priority", "created_at", "started_at",
    "completed_at", "stage", "cost_usd", "uncounted_attempts", "cost_complete",
    "submitted_by", "title", "progress_note", "progress_at", "error_summary",
)  # fmt: skip
STATUS_KEYS = (
    "task_id", "status", "started_at", "completed_at", "stage", "steps", "running_steps",
    "resumes", "session_id", "run_id", "cost_usd", "cost_partial", "tokens_used", "waiting",
    "kill_reason", "recovery", "attempts_by_mode", "uncounted_attempts", "cost_complete",
    "output", "submitted_by", "title", "progress_note", "progress_at", "error_summary",
    "kind", "agent", "branch", "live",
)  # fmt: skip
OUTPUT_KEYS = ("tokens_used", "cost_usd")
# A lifecycle's result (``output.return``): its status and stage, and from ``result`` only ids,
# enum values, booleans and shas; ``branch`` follows the task's branch rule.
RETURN_KEYS = ("status", "stage")
RESULT_KEYS = ("branch", "gate", "review", "merge_sha", "merged", "approved_head")
SHA = re.compile(r"[0-9a-f]{40}|[0-9a-f]{64}")
STAGE = re.compile(r"[a-z0-9-]{1,80}(@a[0-9]{1,4})?")  # a workflow step label
ENUMS = {
    "status": frozenset({"completed", "needs_human", "stage_failed", "cancelled"}),
    "gate": frozenset({"green", "red"}),
    "review": frozenset({"approve", "changes"}),
}
STEP_KEYS = (
    "label", "phase", "status", "started_count", "cached", "agent_id", "started_at",
    "finished_at", "timing",
)  # fmt: skip


def _only(payload: dict[str, Any], keys: tuple[str, ...]) -> dict[str, Any]:
    return {key: payload[key] for key in keys if key in payload}


def reports_list(payload: dict[str, Any]) -> dict[str, Any]:
    view = _only(payload, LIST_KEYS)
    if isinstance(view.get("tasks"), list):
        view["tasks"] = [_only(row, LIST_ROW_KEYS) for row in view["tasks"]]
    return view


def _valid(key: str, value: Any) -> bool:
    """Only the shape a lifecycle return gives a key: a stage agent may have relayed anything."""
    if key in ("merge_sha", "approved_head"):
        return isinstance(value, str) and SHA.fullmatch(value) is not None
    if key == "merged":
        return isinstance(value, bool)
    if key == "stage":
        return isinstance(value, str) and STAGE.fullmatch(value) is not None
    allowed = ENUMS.get(key)
    return isinstance(value, str) and (allowed is None or value in allowed)


def _lifecycle_result(value: Any, branch: str | None) -> dict[str, Any] | None:
    """``branch``: the task's branch as reports scope shows it (None when hidden); the result's
    branch is shown only when it is that one."""
    if not isinstance(value, dict):
        return None
    result = value.get("result")
    found = _only(value, RETURN_KEYS)
    if isinstance(result, dict):
        found.update(_only(result, RESULT_KEYS))
    out = {key: item for key, item in found.items() if key == "branch" or _valid(key, item)}
    if "branch" in out:
        out["branch"] = branch if branch is not None and out["branch"] == branch else None
    return out


def reports_status(payload: dict[str, Any]) -> dict[str, Any]:
    view = _only(payload, STATUS_KEYS)
    if "branch" in view and payload.get("branch_from_title") is not True:
        view["branch"] = None
    if isinstance(view.get("output"), dict):
        output = view["output"]
        view["output"] = _only(output, OUTPUT_KEYS)
        if payload.get("kind") == "lifecycle":
            result = _lifecycle_result(output.get("return"), view.get("branch"))
            if result:
                view["output"]["result"] = result
    elif "output" in view:
        view["output"] = None
    if isinstance(view.get("steps"), list):
        view["steps"] = [_only(step, STEP_KEYS) for step in view["steps"]]
    return view
