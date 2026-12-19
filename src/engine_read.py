"""Read side: task status, keyset-paged list, busy agents, task counts."""

import asyncio
import base64
import binascii
import json
from contextlib import suppress
from typing import TYPE_CHECKING, Any

import aiosqlite

from src import engine_lifecycle, recovery, stream, usage
from src.database import get_db
from src.logpager import iso
from src.redact import Redactor
from src.reports.query import submitter_clause
from src.reports.textfields import ELLIPSIS, TITLE_CAP, error_summary, one_line
from src.tasks import Task

if TYPE_CHECKING:
    from src.engine import TaskEngine

MAX_LIST_LIMIT = 100


def iso_or_none(ts: float | None) -> str | None:
    return None if ts is None else iso(ts)


ERROR_STATUSES = frozenset({"failed", "cancelled"})


def observed_fields(task: Task, redactor: Redactor) -> dict[str, Any]:
    """Who asked, the title, the latest progress line and the error line of a task, each one
    line, redacted and capped (``src.reports.textfields``): what reports scope may show."""
    title = one_line(task.title, TITLE_CAP, redactor) or one_line(
        task.description, TITLE_CAP, redactor
    )
    failed = task.status in ERROR_STATUSES
    return {
        "submitted_by": task.submitted_by,
        "title": title,
        "progress_note": task.progress_note,  # stored capped and redacted (src.progress)
        "progress_at": task.progress_at,
        "error_summary": error_summary(task.error, redactor) if failed else None,
    }


BACKGROUND_DESCRIPTION_CAP = 160
WORKFLOW_TASK = "local_workflow"  # the background task type of a Workflow run


def _branch_from_title(engine: "TaskEngine", task: Task) -> bool:
    """Whether the branch name is the current template over the title as reports scope
    shows it (``observed_fields``: shaped, capped with "…"; the "…" dropped): the branch then
    shows nothing the title does not (reports scope shows the branch only then). A title cut at
    the cap qualifies when the slug of its shown part is the branch's (the slug keeps 40
    characters): the cut hides nothing the branch shows. A branch named before slugs were cut at
    a word's end qualifies by the old cut."""
    roles = engine.roles
    if not task.branch or roles is None:
        return False
    shown = observed_fields(task, engine.redactor)["title"]
    if shown is None:
        return False
    try:
        return task.branch in roles.branch_names(shown.removesuffix(ELLIPSIS), task.id)
    except (KeyError, IndexError, ValueError):
        return False


async def live_activity(
    engine: "TaskEngine", task: Task, db: aiosqlite.Connection
) -> dict[str, Any] | None:
    """What a running task's open attempt is doing, as its watcher last read the stream: the
    last stream activity, the last parent tool, the parent tool call still in flight (single
    tasks; a lifecycle's parent is in its Workflow call) and the session's running background
    tasks (descriptions one line, redacted, capped). None when the task is not running or the
    watcher has not read the stream yet."""
    if task.status != "running":
        return None
    async with db.execute(
        "SELECT MAX(n) AS n FROM attempts WHERE task_id = ? AND ended_at IS NULL", (task.id,)
    ) as cur:
        n = (await cur.fetchone() or {"n": None})["n"]
    cached = None if n is None else engine.activity.get(task.id, n)
    if cached is None:
        return None
    flight = cached.oldest_in_flight() if not task.is_lifecycle else None
    # A lifecycle's own Workflow run is a background task of its parent: always there.
    background = [
        b for b in cached.background if not (task.is_lifecycle and b.task_type == WORKFLOW_TASK)
    ]
    return {
        "last_activity_at": iso_or_none(cached.last_event_at),
        "last_tool": cached.last_tool,
        "in_flight_tool": None if flight is None else flight.name,
        "in_flight_since": None if flight is None else iso(flight.since),
        "background_tasks": [
            {
                "description": one_line(b.description, BACKGROUND_DESCRIPTION_CAP, engine.redactor),
                "type": b.task_type,
                "started_at": iso_or_none(b.started_at),
            }
            for b in background
        ],
    }


def _encode_cursor(created_at: float, task_id: str) -> str:
    return base64.urlsafe_b64encode(json.dumps([created_at, task_id]).encode()).decode()


def _decode_cursor(cursor: str) -> tuple[float, str]:
    try:
        created_at, task_id = json.loads(base64.urlsafe_b64decode(cursor.encode()))
    except (ValueError, TypeError, binascii.Error) as exc:
        raise ValueError("invalid cursor") from exc
    if not isinstance(created_at, int | float) or not isinstance(task_id, str):
        raise ValueError("invalid cursor")
    return float(created_at), task_id


async def status(engine: "TaskEngine", task_id: str) -> dict[str, Any]:
    db = get_db()
    row = await engine._fetch(db, task_id)
    if row is None:
        return {"task_id": task_id, "status": "not_found", "error": f"task {task_id} not found"}
    task = Task.from_row(row)
    cost, tokens, partial = await task_usage(engine, task, db)
    uncounted = (await usage.uncounted_attempts(db, [task_id])).get(task_id, 0)
    steps = (
        await engine_lifecycle.step_list(
            task_id,
            task.status,
            engine_lifecycle.step_source_of(engine.runstore, task, engine.settings.claude_home),
        )
        if task.is_lifecycle
        else []
    )
    waiting = await waiting_of(engine, task, db)
    ended_wait = await _ended_during_rate_limit_wait(task)
    return {
        "task_id": task.id,
        "status": task.status,
        "output": json.loads(task.output_json) if task.output_json else None,
        "error": task.error,
        "started_at": iso_or_none(task.started_at),
        "completed_at": iso_or_none(task.completed_at),
        "stage": engine_lifecycle.current_stage(task, steps) if task.is_lifecycle else None,
        "steps": steps,
        "running_steps": [s["label"] for s in steps if s["status"] == "running"],
        "resumes": task.resumes,
        "session_id": task.session_id,
        "run_id": task.run_id,
        "question": json.loads(task.question_json) if task.question_json else None,
        "cost_usd": cost,
        "cost_partial": partial,
        "tokens_used": tokens,
        "uncounted_attempts": uncounted,
        # A running attempt's spend is not final (``partial``): never complete while it runs.
        "cost_complete": uncounted == 0 and task.status != "running",
        "waiting": waiting,
        "kill_reason": task.kill_reason,
        "recovery": _recovery(engine, task, waiting, ended_wait=ended_wait),
        "attempts_by_mode": await _attempts_by_mode(db, task.id),
        "kind": task.kind,
        "agent": task.agent,
        "branch": task.branch,
        "branch_from_title": _branch_from_title(engine, task),
        "live": await live_activity(engine, task, db),
        **observed_fields(task, engine.redactor),
    }


async def _attempts_by_mode(db: aiosqlite.Connection, task_id: str) -> dict[str, int]:
    """Claimed attempts per mode (``attempt_started`` events, a sweep re-queue's unspawned one
    included): ``resume`` counts answer resumes too, unlike ``recovery.resumes`` (the budget)."""
    counts = dict.fromkeys(("first", "resume", "fresh"), 0)
    async with db.execute(
        "SELECT json_extract(data_json, '$.mode') AS mode, count(*) AS n FROM events "
        "WHERE task_id = ? AND type = 'attempt_started' GROUP BY mode",
        (task_id,),
    ) as cur:
        for r in await cur.fetchall():
            if r["mode"] in counts:
                counts[r["mode"]] = int(r["n"])
    return counts


async def task_usage(
    engine: "TaskEngine", task: Task, db: aiosqlite.Connection
) -> tuple[float | None, int | None, bool]:
    """Cost and tokens of a task so far: its finished attempts (written at attempt end) plus, for
    an attempt still running, the last interim ``result`` record of its stream; a lifecycle
    attempt without one yet (its parent waits in the Workflow call) adds the billed tokens of the
    stages measured so far (the running one included), and its cost is None (not known before the
    parent's result: dioxide has no price list). ``partial`` is true while the task runs an
    attempt: the figures can still grow. An open attempt row on a task that is not running (a
    leftover) adds nothing."""
    task_id = task.id
    async with db.execute(
        "SELECT SUM(cost_usd) AS cost, SUM(tokens) AS tokens FROM attempts WHERE task_id = ?",
        (task_id,),
    ) as cur:
        sums = await cur.fetchone()
    cost = float(sums["cost"] or 0.0) if sums else 0.0
    tokens = sums["tokens"] if sums else None
    found = await open_attempt_share(engine, task, db)
    if found is None:
        return cost, tokens, False
    n, share = found
    if share is not None:
        cost += share.cost_usd or 0.0
        tokens = (tokens or 0) + (share.tokens or 0)
    elif task.is_lifecycle:
        if staged := await _stage_tokens(db, task_id, n):
            tokens = (tokens or 0) + staged
        return None, tokens, True
    return cost, tokens, True


async def _stage_tokens(db: aiosqlite.Connection, task_id: str, n: int) -> int:
    """The billed tokens of attempt ``n``'s measured stages (``step_models``), every class."""
    async with db.execute(
        "SELECT SUM(input_tokens + output_tokens + cache_read_tokens + cache_write_5m_tokens "
        "+ cache_write_1h_tokens) AS n FROM step_models WHERE task_id = ? AND attempt_n = ?",
        (task_id, n),
    ) as cur:
        row = await cur.fetchone()
    return int(row["n"] or 0) if row else 0


async def open_attempt_interim(
    engine: "TaskEngine", task: Task, db: aiosqlite.Connection
) -> tuple[int, stream.Result | None] | None:
    """A running task's open attempt: its number and the last interim ``result`` record of its
    stream (None before the first one), from the watcher's activity cache, else the stream's
    tail. None for a task not running (an open attempt row then is a leftover)."""
    if task.status != "running":
        return None
    async with db.execute(
        "SELECT MAX(n) AS n FROM attempts WHERE task_id = ? AND ended_at IS NULL", (task.id,)
    ) as cur:
        open_attempt = (await cur.fetchone() or {"n": None})["n"]
    if open_attempt is None:
        return None
    cached = engine.activity.get(task.id, open_attempt)
    if cached is not None:  # the watcher has read the stream: no file read
        return open_attempt, cached.last_result
    path = engine.runstore.attempt_paths(task.id, open_attempt)[0]
    return open_attempt, await asyncio.to_thread(stream.last_interim_result, path)


async def open_attempt_share(
    engine: "TaskEngine", task: Task, db: aiosqlite.Connection
) -> tuple[int, usage.Usage | None] | None:
    """The open attempt (``open_attempt_interim``): its number and its share of the interim
    record (None before the first one). A resumed session's total includes earlier attempts, so
    the share subtracts them. The one source of interim figures for status, lists and metrics."""
    found = await open_attempt_interim(engine, task, db)
    if found is None:
        return None
    open_attempt, interim = found
    if interim is None:
        return open_attempt, None
    prior = await usage.session_usage_before(db, task.id, open_attempt)
    return open_attempt, usage.attempt_usage(interim, prior)


def _budget(used: float, limit: float) -> dict[str, float]:
    return {"used": used, "left": max(0, limit - used)}


def _rate_limit_wait(
    engine: "TaskEngine", task: Task, waiting: dict[str, Any] | None, ended_wait: bool
) -> dict[str, float]:
    """The rate-limit wait budget. The decider charges a wait up front, so while the task sits
    queued for it the charged seconds split into ``used`` (waited so far) and ``scheduled``. A
    task that ended during such a wait (``ended_wait``: cancelled, say) never spends the rest:
    it stays ``scheduled``, counted against ``completed_at`` instead of now."""
    limit = engine.settings.rate_limit_max_wait_s
    charged = task.rate_limit_waited_s
    at = task.next_attempt_at
    scheduled = 0.0
    if waiting is not None and waiting["why"] == "rate_limit" and at is not None:
        scheduled = min(max(0.0, at - engine._clock()), charged)
    elif ended_wait and at is not None and task.completed_at is not None:
        scheduled = min(max(0.0, at - task.completed_at), charged)
    return {"used": charged - scheduled, "scheduled": scheduled, "left": max(0, limit - charged)}


def _recovery(
    engine: "TaskEngine", task: Task, waiting: dict[str, Any] | None, *, ended_wait: bool = False
) -> dict[str, Any]:
    """The recovery counters, each with what is left of its budget (``recovery.next_action``)."""
    settings = engine.settings
    return {
        "resumes": _budget(task.resumes, settings.max_resumes + task.max_retries),
        "call_retries": _budget(task.call_retries, settings.call_mismatch_retries),
        "stage_retries": _budget(task.stage_retries, recovery.STAGE_FAILED_RESUMES),
        "rate_limit_waited_s": _rate_limit_wait(engine, task, waiting, ended_wait),
    }


async def _ended_during_rate_limit_wait(task: Task) -> bool:
    """Whether a task that is no longer queued or running last scheduled a rate-limit wait (its
    ``next_attempt_at`` is kept on cancel), so the wait may have been cut short by its end."""
    if (
        task.status in ("queued", "running")
        or task.completed_at is None
        or task.next_attempt_at is None
        or not task.rate_limit_waited_s
    ):
        return False
    async with get_db().execute(
        "SELECT data_json FROM events WHERE task_id = ? AND type = 'retry_scheduled' "
        "ORDER BY id DESC LIMIT 1",
        (task.id,),
    ) as cur:
        row = await cur.fetchone()
    return row is not None and json.loads(row["data_json"]).get("why") == recovery.RATE_LIMITED


async def scheduling_event(db: aiosqlite.Connection, task_id: str) -> tuple[str, float | None]:
    """Why a queued task waits, and since when: the last event that scheduled it (a decider's
    ``retry_scheduled`` or a pre-launch sweep's ``sweep_requeued``)."""
    async with db.execute(
        "SELECT type, data_json, at FROM events WHERE task_id = ? "
        "AND type IN ('retry_scheduled', 'sweep_requeued') ORDER BY id DESC LIMIT 1",
        (task_id,),
    ) as cur:
        row = await cur.fetchone()
    data = json.loads(row["data_json"]) if row is not None else {}
    if row is not None and row["type"] == "sweep_requeued":
        why = "sweep_unconfirmed" if "streak" in data else "sweep"
    else:
        why = "rate_limit" if data.get("why") == recovery.RATE_LIMITED else "backoff"
    return why, (row["at"] if row is not None else None)


async def waiting_of(
    engine: "TaskEngine", task: Task, db: aiosqlite.Connection
) -> dict[str, Any] | None:
    """A task queued for a later time: until when, and why (``scheduling_event``)."""
    at = task.next_attempt_at
    if task.status != "queued" or at is None or at <= engine._clock():
        return None
    why, _ = await scheduling_event(db, task.id)
    return {"until": iso(at), "why": why}


async def list_tasks(
    engine: "TaskEngine",
    status: str | None,
    agent: str | None,
    limit: int,
    cursor: str | None,
    *,
    project: str | None = None,
    kind: str | None = None,
    since: float | None = None,
    until: float | None = None,
    task: str | None = None,
    submitted_by: tuple[str, ...] | None = None,
) -> dict[str, Any]:
    """A page of tasks, newest first; ``since``/``until`` bound ``created_at``; ``task`` is one
    task id (at most one row); ``submitted_by``: any of these submitters (``none``: unrecorded)."""
    clauses: list[str] = []
    params: list[Any] = []
    if status:
        clauses.append("status = ?")
        params.append(status)
    for clause, value in (
        ("cwd = ?", project),
        ("kind = ?", kind),
        ("created_at >= ?", since),
        ("created_at < ?", until),
        ("id = ?", task),
    ):
        if value is not None:
            clauses.append(clause)
            params.append(value)
    if submitted_by is not None:
        clause, values = submitter_clause("submitted_by", submitted_by)
        clauses.append(clause)
        params += values
    if agent:
        with suppress(KeyError):
            agent = engine.resolve(agent)
        clauses.append("agent = ?")
        params.append(agent)
    if cursor:
        try:
            created_at, last_id = _decode_cursor(cursor)
        except ValueError as exc:
            return {"error": str(exc)}
        clauses.append("(created_at < ? OR (created_at = ? AND id < ?))")
        params += [created_at, created_at, last_id]
    limit = max(1, min(limit, MAX_LIST_LIMIT))
    where = f" WHERE {' AND '.join(clauses)}" if clauses else ""
    async with get_db().execute(
        f"SELECT * FROM tasks{where} ORDER BY created_at DESC, id DESC LIMIT ?",
        [*params, limit + 1],
    ) as cur:
        found = [Task.from_row(r) for r in await cur.fetchall()]
    page = found[:limit]
    costs, steps = await _page_costs_and_steps([t.id for t in page])
    uncounted = await usage.uncounted_attempts(get_db(), [t.id for t in page])
    tasks = [
        {
            "task_id": t.id, "agent": t.agent, "kind": t.kind, "status": t.status,
            "description": (t.description or "")[:200], "priority": t.priority,
            "created_at": iso_or_none(t.created_at), "started_at": iso_or_none(t.started_at),
            "completed_at": iso_or_none(t.completed_at), "error": t.error,
            "branch": t.branch, "worktree": t.worktree,
            "stage": _stage(t, steps.get(t.id, [])),
            "cost_usd": costs.get(t.id, 0.0),
            "uncounted_attempts": uncounted.get(t.id, 0),
            "cost_complete": not uncounted.get(t.id, 0) and t.status != "running",
            **observed_fields(t, engine.redactor),
        }
        for t in page
    ]  # fmt: skip
    more = len(found) > limit
    next_cursor = _encode_cursor(page[-1].created_at, page[-1].id) if more else None
    return {"tasks": tasks, "count": len(tasks), "next_cursor": next_cursor}


def _stage(task: Task, step_rows: list[Any]) -> str | None:
    if not task.is_lifecycle:
        return None
    return engine_lifecycle.current_stage(task, engine_lifecycle.step_items(step_rows, task.status))


async def _page_costs_and_steps(
    ids: list[str],
) -> tuple[dict[str, float], dict[str, list[Any]]]:
    """Finished-attempt cost and mirrored step rows for a page of tasks: one grouped query each,
    whatever the page size."""
    if not ids:
        return {}, {}
    db = get_db()
    marks = ",".join("?" * len(ids))
    async with db.execute(
        f"SELECT task_id, SUM(cost_usd) AS cost FROM attempts WHERE task_id IN ({marks}) "
        "GROUP BY task_id",
        ids,
    ) as cur:
        costs = {r["task_id"]: float(r["cost"] or 0.0) for r in await cur.fetchall()}
    steps: dict[str, list[Any]] = {}
    async with db.execute(
        f"SELECT * FROM steps WHERE task_id IN ({marks}) ORDER BY started_at, rowid", ids
    ) as cur:
        for r in await cur.fetchall():
            steps.setdefault(r["task_id"], []).append(r)
    return costs, steps


async def busy_agents() -> set[str]:
    async with get_db().execute(
        "SELECT DISTINCT agent FROM tasks WHERE status = 'running' AND agent IS NOT NULL"
    ) as cur:
        return {r["agent"] for r in await cur.fetchall()}


async def task_counts(engine: "TaskEngine") -> dict[str, int]:
    db = get_db()
    return {s: await engine._count(db, s) for s in ("queued", "running", "needs_human")}
