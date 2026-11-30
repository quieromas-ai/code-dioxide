"""The task's progress note: the agent's latest sentence, kept on the ``tasks`` row so a finished
or ``needs_human`` task still shows its last one.

Single tasks: the parent's latest assistant text (``ActivityBook``). Lifecycle tasks: the running
stage's latest assistant text, tailed from its transcript at each step mirror
(``engine_lifecycle``), so the note trails the stage by about one ``MIRROR_INTERVAL_S``.

Written at most once per watcher poll and only when the capped value changed, so a quiet or
repetitive agent never costs a write.
"""

import logging
import time
from typing import TYPE_CHECKING, Any

from src.database import write_tx
from src.logpager import iso
from src.reports.textfields import PROGRESS_NOTE_CAP, one_line
from src.serverlog import LOGGER_NAME

if TYPE_CHECKING:
    from src.engine import TaskEngine
    from src.engine_watch import Attempt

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
