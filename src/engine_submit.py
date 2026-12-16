"""Submit: input validation, the new ``tasks`` row, dedupe + insert in one transaction."""

import asyncio
import hashlib
import json
import os
import subprocess
import time
import uuid
from dataclasses import dataclass
from pathlib import Path
from typing import TYPE_CHECKING, Any

import aiosqlite

from src import engine_sweep, engine_watch, journal
from src.config import MERGE_SUBJECT_MAX_CHARS, TASK_MERGE_STRATEGIES
from src.database import get_db, write_tx
from src.dedupe import find_duplicate, fingerprint
from src.reports.textfields import normalize_submitter
from src.runstore import render_brief
from src.tasks import KIND_LIFECYCLE, KIND_SINGLE, TERMINAL, Task

if TYPE_CHECKING:
    from src.engine import TaskEngine

MIN_PRIORITY, MAX_PRIORITY = 1, 5
MAX_RETRIES_LIMIT = 10


class Rejected(Exception):
    """A submit that is refused with a clean message."""


@dataclass(frozen=True)
class Attribution:
    """Who asked and what to call the task, as declared by the submitting client (not
    authenticated: every client shares the admin token). ``submitted_by`` is already resolved
    (``textfields.submitter_of``); ``title`` is stored raw and shaped only on read."""

    submitted_by: str | None = None
    title: str | None = None


def _attribution_columns(attribution: Attribution | None) -> dict[str, str | None]:
    found = attribution or Attribution()
    if found.title is not None and not isinstance(found.title, str):
        raise Rejected("title must be a string")
    # Lifecycle stages run inside this one task row (no child task is created), so every stage
    # is attributed to the task's submitter: cost-by-submitter rollups stay whole.
    return {
        "submitted_by": normalize_submitter(found.submitted_by),
        "title": found.title if found.title and found.title.strip() else None,
    }


def _is_int(value: Any) -> bool:
    return isinstance(value, int) and not isinstance(value, bool)


def _check_numbers(priority: Any, max_retries: Any) -> None:
    if not _is_int(priority) or not MIN_PRIORITY <= priority <= MAX_PRIORITY:
        raise Rejected(f"priority must be an integer {MIN_PRIORITY}..{MAX_PRIORITY}")
    if not _is_int(max_retries) or not 0 <= max_retries <= MAX_RETRIES_LIMIT:
        raise Rejected(f"max_retries must be an integer 0..{MAX_RETRIES_LIMIT}")


async def position(db: aiosqlite.Connection, task_id: str) -> int:
    """Queued tasks the scheduler would start before this one; 0 unless it is queued."""
    async with db.execute(
        "SELECT COUNT(*) AS n FROM tasks t JOIN tasks o ON o.status = 'queued' AND o.id != t.id "
        "WHERE t.id = ? AND t.status = 'queued' AND (o.priority > t.priority OR "
        "(o.priority = t.priority AND (o.created_at < t.created_at OR "
        "(o.created_at = t.created_at AND o.id < t.id))))",
        (task_id,),
    ) as cur:
        row = await cur.fetchone()
    return int(row["n"]) if row else 0


def _git_out(cwd: str, *args: str) -> str | None:
    """A git command's stdout, stripped; None when it fails or cannot run."""
    try:
        out = subprocess.run(
            ["git", "-C", cwd, *args], capture_output=True, text=True, timeout=30, check=False
        )
    except (OSError, subprocess.SubprocessError):
        return None
    return out.stdout.strip() if out.returncode == 0 else None


def _default_branch(cwd: str) -> str | None:
    """The branch a lifecycle merges into when the caller names none: the local branch that
    origin/HEAD points at, else a local ``main`` or ``master``; None when there is none. Never
    the checked-out branch: that may be unrelated work, and the merge would move it."""
    candidates = []
    remote_head = _git_out(cwd, "symbolic-ref", "-q", "--short", "refs/remotes/origin/HEAD")
    if remote_head and remote_head.startswith("origin/"):
        candidates.append(remote_head.removeprefix("origin/"))
    candidates += ["main", "master"]
    for name in candidates:
        if _git_out(cwd, "rev-parse", "--verify", "-q", f"refs/heads/{name}") is not None:
            return name
    return None


def _current_branch(cwd: str) -> str | None:
    branch = _git_out(cwd, "rev-parse", "--abbrev-ref", "HEAD")
    return branch if branch and branch != "HEAD" else None


async def submit(
    engine: "TaskEngine",
    agent: str,
    description: str,
    input_context: Any,
    priority: int,
    max_retries: int,
    *,
    kind_override: str | None = None,
    dedupe: bool = True,
    attribution: Attribution | None = None,
) -> dict[str, Any]:
    try:
        _check_numbers(priority, max_retries)
        attributed = _attribution_columns(attribution)
        row, context = await new_row(
            engine, agent, description, input_context, kind_override, dedupe,
            title=attributed["title"],
        )  # fmt: skip
        row.update(attributed)
    except Rejected as exc:
        return {"error": str(exc), "status": "rejected"}
    row.update(priority=priority, max_retries=max_retries)
    task_id = row["id"]
    # Inputs first: once the row commits the scheduler may launch the task at any moment.
    lifecycle = row["kind"] == KIND_LIFECYCLE
    pinned = context.get("approved_plan") if lifecycle else None
    # Resolved once, here: an edit of projects.yaml applies to tasks submitted after it.
    roles = engine.roles
    verify = roles.projects.get(row["cwd"]) if lifecycle and roles is not None else None
    try:
        brief = render_brief(description, context)
        subject = context.get("merge_subject") if lifecycle else None
        engine.runstore.write_inputs(
            task_id, brief, pinned, verify_command=verify, merge_subject=subject
        )
    except Exception as exc:
        engine.runstore.remove(task_id)
        error = f"could not write the task inputs: {type(exc).__name__}: {exc}"
        return {"error": error, "status": "rejected"}
    try:
        result = await _insert(engine, row, dedupe)
    except Exception:  # rolled back: no row (a cancellation keeps the dir; prune removes it)
        engine.runstore.remove(task_id)
        raise
    if result.get("task_id") != task_id:  # dedupe hit or queue full: no row was inserted
        engine.runstore.remove(task_id)
    else:
        engine._wake.set()
    return result


async def _insert(engine: "TaskEngine", row: dict[str, Any], dedupe: bool) -> dict[str, Any]:
    """Dedupe + queue cap + insert in one transaction; the submit result."""
    async with write_tx() as db:
        if dedupe and row["fingerprint"]:
            window = float(engine.settings.dedupe_window_s)
            existing = await find_duplicate(db, row["fingerprint"], window, row["created_at"])
            if existing is not None:
                # Counted by /metrics/savings: submitted + deduplicated = submit calls.
                await engine._event(db, existing, "deduplicated", {"agent": row["agent"]})
                return {
                    "task_id": existing,
                    "status": await engine._column(db, existing, "status"),
                    "position": await position(db, existing),
                    "deduplicated": True,
                }
        depth = await engine._count(db, "queued")
        if depth >= engine.settings.task_queue_size:
            return {"error": f"queue is full ({depth} queued)", "status": "rejected"}
        cols = ", ".join(row)
        marks = ", ".join("?" * len(row))
        await db.execute(f"INSERT INTO tasks ({cols}) VALUES ({marks})", list(row.values()))
        submitted = {"agent": row["agent"]}
        if row.get("submitted_by") is not None:  # every MCP submit has one (else "unknown")
            submitted["submitted_by"] = row["submitted_by"]
        await engine._event(db, row["id"], "submitted", submitted)
        if row["fingerprint"]:
            similar = await engine._similar(db, row["fingerprint"], row["id"])
            if similar is not None:
                await engine._event(db, row["id"], "similar_active_task", {"similar": similar})
        ahead = await position(db, row["id"])
    return {"task_id": row["id"], "status": "queued", "position": ahead, "deduplicated": False}


async def _session_to_continue(engine: "TaskEngine", earlier: Any, agent: str, cwd: str) -> str:
    """The session of ``continue_task`` (an earlier single task): the new task's first session
    is a fork of it (its context, a new session id). It must have ended, with the same agent
    and project directory (sessions are stored per directory)."""
    if not isinstance(earlier, str) or not earlier:
        raise Rejected("continue_task must be a task id")
    row = await engine._fetch(get_db(), earlier)
    if row is None:
        raise Rejected(f"continue_task {earlier} not found")
    task = Task.from_row(row)
    if task.kind != KIND_SINGLE:
        raise Rejected("continue_task must name a single task")
    if task.status not in TERMINAL:
        raise Rejected(f"continue_task {earlier} has not ended (status {task.status})")
    if task.agent != agent:
        raise Rejected(f"continue_task {earlier} ran agent {task.agent}, not {agent}")
    if task.cwd != cwd:
        raise Rejected(f"continue_task {earlier} ran in another project directory")
    if not task.session_id:
        raise Rejected(f"continue_task {earlier} has no session to continue")
    transcript = engine.settings.claude_home / "projects" / journal.slug(cwd)
    if not (transcript / f"{task.session_id}.jsonl").is_file():  # Claude Code cleaned it up
        raise Rejected(f"continue_task {earlier}: its session is no longer available")
    return task.session_id


def _check_merge_options(context: dict[str, Any]) -> None:
    """``merge_strategy`` (one of TASK_MERGE_STRATEGIES) and ``merge_subject`` (the merge
    commit message, used verbatim: a non-empty first line, at most MERGE_SUBJECT_MAX_CHARS)."""
    strategy = context.get("merge_strategy")
    if strategy is not None and strategy not in TASK_MERGE_STRATEGIES:
        raise Rejected(
            f"merge_strategy must be one of {', '.join(TASK_MERGE_STRATEGIES)} (got {strategy!r})"
        )
    subject = context.get("merge_subject")
    if subject is None:
        return
    if not isinstance(subject, str) or not subject.split("\n", 1)[0].strip():
        raise Rejected("merge_subject must be a string with a non-empty first line")
    if len(subject) > MERGE_SUBJECT_MAX_CHARS:
        raise Rejected(f"merge_subject is longer than {MERGE_SUBJECT_MAX_CHARS} characters")


async def new_row(
    engine: "TaskEngine",
    agent: str,
    description: str,
    ctx: Any,
    kind_override: str | None,
    dedupe: bool,
    title: str | None = None,
) -> tuple[dict[str, Any], dict[str, Any]]:
    """Validate the request and build the ``tasks`` row (git runs here, outside any tx)."""
    if not isinstance(description, str) or not description.strip():
        raise Rejected("description is required")
    if ctx is not None and not isinstance(ctx, dict):
        raise Rejected("input_context must be a JSON object")
    context: dict[str, Any] = ctx or {}
    try:
        context_json = json.dumps(context, ensure_ascii=False, allow_nan=False)
        (description + context_json).encode("utf-8")
    except (TypeError, ValueError) as exc:  # UnicodeEncodeError: a lone surrogate
        raise Rejected(f"input is not valid JSON text: {exc}") from None
    try:
        slug = engine.resolve(agent)
    except KeyError:
        raise Rejected(f"unknown agent '{agent}'") from None
    roles = engine.roles
    lifecycle_agent = roles.lifecycle_agent if roles is not None else None
    kind = kind_override or (KIND_LIFECYCLE if slug == lifecycle_agent else KIND_SINGLE)
    raw_dir = context.get("project_dir") or engine.settings.default_project_dir
    if not isinstance(raw_dir, str | Path):
        raise Rejected("project_dir must be a path (input_context or default_project_dir)")
    cwd = os.path.realpath(os.path.expanduser(raw_dir))
    if not os.path.isdir(cwd):
        raise Rejected(f"project_dir {cwd} is not a directory")
    base = context.get("base_branch")
    if not isinstance(base, str) or not base:
        # A lifecycle merges into its base: the repository's default branch unless named. A
        # single task only records the branch it runs on.
        find = _default_branch if kind == KIND_LIFECYCLE else _current_branch
        base = await asyncio.to_thread(find, cwd)
    task_id = str(uuid.uuid4())
    branch = worktree = None
    if kind == KIND_LIFECYCLE:
        _check_merge_options(context)
        if base is None:
            raise Rejected(
                f"project_dir {cwd} has no default branch (origin/HEAD, main or master): "
                "give input_context.base_branch"
            )
        # Named after the title (the given one, else the description's first line): a branch
        # shows nothing a task's title does not.
        branch = roles.branch_name(title or description, task_id) if roles is not None else ""
        cwd_hash = hashlib.sha1(cwd.encode()).hexdigest()[:8]
        worktree = str(engine.settings.worktrees_dir / cwd_hash / task_id[:8])
    now = time.time()
    args: dict[str, Any] = {"task_id": task_id, "run_dir": str(engine.runstore.task_dir(task_id))}
    if (earlier := context.get("continue_task")) is not None:
        if kind == KIND_LIFECYCLE:
            raise Rejected("continue_task is for single tasks only")
        args["fork_session"] = await _session_to_continue(engine, earlier, slug, cwd)
    row = {
        "id": task_id,
        "agent": slug,
        "kind": kind,
        "description": description,
        "input_context": context_json,
        "status": "queued",
        "fingerprint": fingerprint(slug, description, context, cwd) if dedupe else None,
        "cwd": cwd,
        "base_branch": base,
        "branch": branch,
        "worktree": worktree,
        "args_json": json.dumps(args),
        "created_at": now,
        "updated_at": now,
    }
    return row, context


async def cancel(engine: "TaskEngine", task_id: str) -> dict[str, Any]:
    """Cancel writes ``cancelled`` directly; a running attempt's kill goes through the one
    kill-per-attempt path (``engine_watch.request_kill``), which the watchdog retries."""
    now = time.time()
    async with write_tx() as db:
        row = await engine._fetch(db, task_id)
        if row is None:
            return {"task_id": task_id, "error": f"task {task_id} not found"}
        task = Task.from_row(row)
        if task.status in TERMINAL:
            error = f"task is {task.status}"
            return {"task_id": task_id, "status": task.status, "error": error}
        await db.execute(
            "UPDATE tasks SET kill_reason = 'cancel', status = 'cancelled', completed_at = ?, "
            "updated_at = ? WHERE id = ?",
            (now, now, task_id),
        )
        await engine._event(db, task_id, "cancelled", {"from": task.status})
        in_flight = task_id in engine._attempts or task_id in engine._launching
        sweep_idle = not in_flight and await engine_sweep.cancel_idle(engine, db, task)
        if not in_flight:
            # No waiter (e.g. after a restart): close the open attempt row here, or it would
            # hold its concurrency slot forever.
            await db.execute(
                "UPDATE attempts SET ended_at = ?, outcome = 'cancelled', reason = 'cancel', "
                "running_s = ? - COALESCE(started_at, ?) "
                "WHERE task_id = ? AND n = ? AND ended_at IS NULL",
                (now, now, now, task_id, task.attempt),
            )
    if task.status == "running" and task.pid is not None:
        # Never block the caller for the kill grace; the waiter still closes the attempt.
        # The same one-kill-per-attempt path as every kill (retried by the watchdog).
        key = (task_id, task.attempt)
        engine_watch.request_kill(engine, key, task.pid, task.pid_start, "cancel")
    elif sweep_idle:  # no attempt in flight and the last one ended unclean
        own = engine_sweep.own_claude(task.pid, task.pid_start)
        engine._background(engine._sweep_leftovers(task_id, "cancel", own))
    engine._wake.set()
    return {"task_id": task_id, "status": "cancelled"}
