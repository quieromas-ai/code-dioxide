"""The task's progress note: the agent's latest sentence, kept on the ``tasks`` row so a finished
or ``needs_human`` task still shows its last one.

Single tasks: the parent's latest assistant text (``ActivityBook``). Lifecycle tasks: the running
stage's latest assistant text, tailed from its transcript at each step mirror
(``engine_lifecycle``), so the note trails the stage by about one ``MIRROR_INTERVAL_S``.

Written at most once per watcher poll and only when the capped value changed, so a quiet or
repetitive agent never costs a write. On completion the note becomes the task's outcome
(``final_note``), so it never ends on a line from mid-run.
"""

import logging
import re
import time
from typing import TYPE_CHECKING, Any

from src.database import write_tx
from src.logpager import iso
from src.reports.textfields import PROGRESS_NOTE_CAP, clean_line, one_line
from src.serverlog import LOGGER_NAME

if TYPE_CHECKING:
    from src.engine import TaskEngine
    from src.engine_watch import Attempt
    from src.tasks import Task

_SHA = re.compile(r"[0-9a-f]{40}|[0-9a-f]{64}")
_ENUMS = {"gate": ("green", "red"), "review": ("approve", "changes")}
_KIND = re.compile(r"[a-z_]{1,40}")
_LABEL = re.compile(r"[a-z0-9-]{1,80}(@a[0-9]{1,4})?")
_HEADLINES = {"completed": "Completed", "needs_human": "Waiting on a person", "failed": "Failed"}
_DECORATION = re.compile(r"[`~\-=*_|:+ ]*")
_FENCE = re.compile(r"\s*(```|~~~)")
# A line that is not prose: a heading, a quote, a table row, a list item.
_BLOCK = re.compile(r"\s*(#|>|\||[-*+]\s|\d+[.)]\s)")
_STATUS_HEADER = re.compile(r"pre-?flight\b", re.IGNORECASE)
_LABELS = "outcome|verdict|result|decision|recommendation|conclusion|summary"
_LABELLED = re.compile(
    rf"(?:{_LABELS}|done)(?:\s*\([^)]*\))?(?:\s*:|\s+[—–-])\s+(?P<text>\S.*)", re.IGNORECASE
)
_LABEL_ALONE = re.compile(rf"(?:{_LABELS})\s*:?", re.IGNORECASE)
_TITLED = re.compile(r"(?:outcome|verdict|decision|conclusion)\b", re.IGNORECASE)
STAGE_TEXT = "stage_text"  # watch-state key: the running stage's latest text (lifecycle)
_STORED = "progress_note"  # watch-state key: the note last written (or found on the row)
_log = logging.getLogger(LOGGER_NAME)


def latest_text(engine: "TaskEngine", attempt: "Attempt", state: dict[str, Any]) -> str | None:
    """What the task last said: the running stage's text (lifecycle), else the parent's."""
    task = attempt.task
    if task.is_lifecycle:
        found = state.get(STAGE_TEXT)
        return found if isinstance(found, str) else None
    entry = engine.activity.get(task.id, attempt.n)
    return None if entry is None else entry.last_text


def final_note(
    engine: "TaskEngine",
    task: "Task",
    reply: str | None,
    workflow_return: Any,
    status: str = "completed",
) -> str | None:
    """The note of a task whose attempt just ended in ``status``. A lifecycle (completed, waiting
    on a person, or failed): its outcome (where it stopped, the ask's kind, gate, review, how it
    merged, test counts that differ), built from its return's enum values, shas and numbers. A
    completed single task: the outcome of its final reply (``_reply_outcome``). Capped and
    redacted; None when there is nothing to say."""
    if not task.is_lifecycle and status != "completed":
        return None
    if task.is_lifecycle:
        return one_line(_outcome(workflow_return, status), PROGRESS_NOTE_CAP, engine.redactor)
    return one_line(_reply_outcome(reply or ""), PROGRESS_NOTE_CAP, engine.redactor)


def _reply_outcome(reply: str) -> str | None:
    """The line of a final reply that says how it went: the first outcome it labels
    (``Outcome: …``, ``## Verdict: …``, or the prose right under such a heading), else its first
    line of prose after a status header (``Pre-flight: …``), else its first line with content.
    Never its last line: replies end in footers and next steps. Code blocks count only for that
    last resort."""
    said: list[str] = []  # every line with content
    prose: list[str] = []
    fenced = labelled = False  # labelled: the line above was a label alone
    for raw in reply.splitlines():
        if _FENCE.match(raw):
            fenced = not fenced
            labelled = False
            continue
        line = clean_line(raw)
        if not line or _DECORATION.fullmatch(raw.strip()):
            continue
        said.append(line)
        if fenced:
            continue
        if _LABEL_ALONE.fullmatch(line):
            labelled = True
            continue
        heading = raw.lstrip().startswith("#")
        if _BLOCK.match(raw) and not heading:
            labelled = False  # a label over a list, a table or code names no single outcome
            continue
        if labelled and not heading:
            return line
        # "# Result: March report" is a title; "## Verdict: no-go" is not.
        if (found := _LABELLED.fullmatch(line)) and (not heading or _TITLED.match(line)):
            return found["text"]
        if heading:
            labelled = False
            continue
        if not _STATUS_HEADER.match(line):
            prose.append(line)
    return next(iter(prose or said), None)


def _outcome(value: Any, status: str) -> str | None:
    if not isinstance(value, dict) or status not in _HEADLINES:
        return None
    stage = value.get("stage")
    raw = value.get("result")
    result: dict[str, Any] = raw if isinstance(raw, dict) else {}
    parts = [
        f"{name} {result[name]}" for name, allowed in _ENUMS.items() if result.get(name) in allowed
    ]
    if isinstance(sha := result.get("merge_sha"), str) and _SHA.fullmatch(sha):
        parts.append(f"merged {sha[:12]}")
    elif isinstance(url := result.get("pr_url"), str) and url:
        parts.append("PR opened")  # the URL names the repository: not for reports scope
    elif isinstance(head := result.get("approved_head"), str) and _SHA.fullmatch(head):
        parts.append(f"not merged, approved head {head[:12]}")
    if differing := _count_mismatches(result.get("test_count_mismatches")):
        parts.append(f"test counts differ ({', '.join(differing)})")
    if isinstance(kind := value.get("kind"), str) and _KIND.fullmatch(kind):
        parts.insert(0, kind)
    where = f" at {stage}" if isinstance(stage, str) and _LABEL.fullmatch(stage) else ""
    return f"{_HEADLINES[status]}{where}" + (": " + ", ".join(parts) if parts else "")


def _count_mismatches(value: Any) -> list[str]:
    """``low/high`` per command whose test counts differ between stages: numbers only (a command
    is free text: not for reports scope)."""
    found = []
    for entry in value if isinstance(value, list) else []:
        counts = entry.get("counts") if isinstance(entry, dict) else None
        numbers = {n for n in counts.values() if type(n) is int} if isinstance(counts, dict) else ()
        if len(numbers) > 1:
            found.append("/".join(str(n) for n in sorted(numbers)))
    return found


async def record(engine: "TaskEngine", attempt: "Attempt", state: dict[str, Any]) -> None:
    """Store the latest text as the note when its capped form differs from the stored one.

    Bookkeeping only: a failed write is logged and never changes the attempt's outcome.
    """
    note = one_line(latest_text(engine, attempt, state), PROGRESS_NOTE_CAP, engine.redactor)
    if note is None or note == state.get(_STORED, attempt.task.progress_note):
        return
    try:
        async with write_tx() as db:
            await db.execute(
                "UPDATE tasks SET progress_note = ?, progress_at = ? WHERE id = ?",
                (note, iso(time.time()), attempt.task.id),
            )
    except Exception:
        _log.exception("progress note write failed", extra={"task_id": attempt.task.id})
        return
    state[_STORED] = note
