"""The Content family: text behind the content scope (and admin), always redacted by the route.

Sources: the task row (description, input context, args); the attempt streams (the workflow
script the parent launched, ``system/task_started.prompt``); the attempt agent snapshots
(``attempt-N.agents.json``); the workflow run through ``RunLocator`` (live while running, the
run-store copy afterwards: stage results from the journal, previews from the run file's
progress, stage transcripts). A file retention removed is ``PRUNED_FIELD`` for that field.
"""

import asyncio
import contextlib
import json
import os
import re
import subprocess
from collections.abc import Collection, Mapping
from pathlib import Path
from typing import Any

import aiosqlite

from src import debug, journal
from src.engine import TaskEngine
from src.reports import events
from src.reports.entities import NotFound, resolve_agent
from src.reports.query import Filters, QueryError
from src.runlocator import RunLocator, TaskView, load_view
from src.stage_measure import GIT_DIFF_TIMEOUT_S
from src.stages import normalize_stage

PRUNED_FIELD: dict[str, Any] = {"available": False, "reason": "pruned"}


def _gone(pruned: bool) -> Any:
    """What a missing source reads as: the pruned marker when retention removed the run
    store, else null (not written yet, or never)."""
    return PRUNED_FIELD if pruned else None


async def _view(db: aiosqlite.Connection, task_id: str) -> Any:
    view = await load_view(task_id, db)
    if view is None:
        raise NotFound(f"task {task_id} not found")
    return view


async def task_events(
    db: aiosqlite.Connection, task_id: str, types: list[str] | None, params: Mapping[str, str]
) -> dict[str, Any]:
    """Every event of the task with its full data, paged by id (no window)."""
    async with db.execute("SELECT 1 FROM tasks WHERE id = ?", (task_id,)) as cur:
        if await cur.fetchone() is None:
            raise NotFound(f"task {task_id} not found")
    return await events.events(db, Filters(task=task_id), types, params, full=True)


async def agent_prompt(engine: TaskEngine, name: str) -> dict[str, Any]:
    await engine.refresh_agents()
    slug = resolve_agent(engine, name)
    agent = engine.agents.get(slug)
    if agent is None:
        raise NotFound(f"agent {name} not found")
    return {
        "id": slug, "model": agent.model, "effort": agent.effort, "tools": agent.tools,
        "disallowed_tools": agent.disallowed_tools, "system_prompt": agent.prompt,
    }  # fmt: skip


def _json_file(path: Path, pruned: bool) -> Any:
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return _gone(pruned)


def _workflow_script(paths: list[Path], pruned: bool) -> Any:
    """The workflow script of the newest attempt that launched one (its stream's
    ``system/task_started`` record), read line by line."""
    for path in paths:
        try:
            with path.open(encoding="utf-8", errors="replace") as fh:
                for raw in fh:
                    if '"task_started"' not in raw:
                        continue
                    with contextlib.suppress(ValueError):
                        record = json.loads(raw)
                        if record.get("type") == "system" and record.get("subtype") == (
                            "task_started"
                        ):
                            prompt = record.get("prompt")
                            if isinstance(prompt, str):
                                return prompt
        except OSError:
            continue
    return _gone(pruned)


def _first_prompt(path: Path, pruned: bool) -> Any:
    """The first ``user`` record's text of a stage transcript; ``_gone`` when missing."""
    try:
        with path.open(encoding="utf-8", errors="replace") as fh:
            for raw in fh:
                try:
                    record = json.loads(raw)
                except ValueError:
                    continue
                if not isinstance(record, dict) or record.get("type") != "user":
                    continue
                content = (record.get("message") or {}).get("content")
                if isinstance(content, str):
                    return content
                if isinstance(content, list):
                    return "\n".join(
                        item.get("text", "") for item in content
                        if isinstance(item, dict) and item.get("type") == "text"
                    )  # fmt: skip
                return None
    except OSError:
        return _gone(pruned)
    return None


def _loads(raw: str | None) -> Any:
    try:
        return json.loads(raw) if raw else None
    except ValueError:
        return None


async def task_prompts(
    engine: TaskEngine, db: aiosqlite.Connection, task_id: str
) -> dict[str, Any]:
    view = await _view(db, task_id)
    task = view.task
    numbers = [a["n"] for a in view.attempts]

    def files() -> dict[str, Any]:
        store = engine.runstore
        pruned = debug.pruned(engine, view)
        script = None
        if task.is_lifecycle:
            streams = [store.attempt_paths(task.id, n)[0] for n in reversed(numbers)]
            script = _workflow_script(streams, pruned)
        agents = [
            {"n": n, "definitions": _json_file(store.attempt_agents_path(task.id, n), pruned)}
            for n in numbers
        ]
        stages = []
        if task.is_lifecycle:
            run = RunLocator(engine, view)
            previews = {p["label"]: p.get("promptPreview") for p in run.progress()}
            # The stages the database knows, then any only the live run lists yet.
            labels = [s["label"] for s in sorted(view.steps, key=_started)]
            labels += [label for label in previews if label not in labels]
            for label in labels:
                stages.append({
                    "label": label,
                    "prompt_preview": previews[label] if label in previews else _gone(pruned),
                    "prompt": _first_prompt(run.step_path(label), pruned),
                })  # fmt: skip
        return {"workflow_script": script, "agents": agents, "stages": stages}

    found = await asyncio.to_thread(files)
    return {
        "task": task.id, "description": task.description,
        "input_context": _loads(task.input_context), "args": _loads(task.args_json),
        **found,
    }  # fmt: skip


def _started(step: Mapping[str, Any]) -> tuple[float, str]:
    return (step["started_at"] or 0.0, step["label"])


def _known_label(view: Any, run: RunLocator, label: str) -> bool:
    return any(s["label"] == label for s in view.steps) or any(
        s.label == label for s in run.steps()
    )


async def stage_result(
    engine: TaskEngine, db: aiosqlite.Connection, task_id: str, label: str
) -> dict[str, Any]:
    view = await _view(db, task_id)

    def read() -> dict[str, Any] | None:
        run = RunLocator(engine, view)
        if not _known_label(view, run, label):
            return None
        pruned = debug.pruned(engine, view)
        step = next((s for s in run.steps() if s.label == label), None)
        progress = run.progress()
        entry = (
            journal.progress_entry(step, progress)
            if step is not None
            else next((p for p in progress if p["label"] == label), None)
        )
        preview = entry.get("resultPreview") if entry is not None else None
        result = step.result if step is not None else None
        return {
            "label": label,
            "result_preview": PRUNED_FIELD if pruned and entry is None else preview,
            "result": PRUNED_FIELD if pruned and step is None else result,
            "paths_unreviewed": _paths_unreviewed(engine, view, run, label, step),
            "claims_unverified": _claims_unverified(engine, view, run, label, step),
        }

    found = await asyncio.to_thread(read)
    if found is None:
        raise NotFound(f"stage {label} of task {task_id} not found")
    return {**found, "files_changed": await _files_changed(db, task_id, label)}


# A Read result prefixes each line with its number and a tab (``4\t+++ b/x.py``).
_HEADER_TEMPLATE = r'^(?:[ ]*\d+\t)?{mark} (?:"{side}/((?:[^"\\]|\\.)*)"|{side}/(.+?))\s*$'
_DIFF_HEADER = re.compile(_HEADER_TEMPLATE.format(mark=r"\+\+\+", side="b"), re.M)
_OLD_DIFF_HEADER = re.compile(_HEADER_TEMPLATE.format(mark="---", side="a"), re.M)
_C_ESCAPES = {"a": 7, "b": 8, "t": 9, "n": 10, "v": 11, "f": 12, "r": 13}
_ESCAPE = re.compile(r"\\([0-7]{3}|.)")


def _unquote(quoted: str) -> str:
    """A path git printed C-quoted (``core.quotePath``): ``\\NNN`` octal bytes (UTF-8), the
    usual one-letter escapes, and ``\\"`` / ``\\\\``."""
    out = bytearray()
    pos = 0
    for m in _ESCAPE.finditer(quoted):
        out += quoted[pos : m.start()].encode()
        code = m.group(1)
        if len(code) == 3:
            out.append(int(code, 8))
        else:
            out += bytes([_C_ESCAPES[code]]) if code in _C_ESCAPES else code.encode()
        pos = m.end()
    out += quoted[pos:].encode()
    return out.decode("utf-8", errors="replace")


def _diff_headers(text: str, old: bool = False) -> set[str]:
    """The ``<path>`` of every ``+++ b/<path>`` (or git-quoted ``+++ "b/<path>"``) line, also
    behind a Read result's line-number prefix; ``old``: of the ``--- a/<path>`` lines instead."""
    found = (_OLD_DIFF_HEADER if old else _DIFF_HEADER).findall(text)
    return {_unquote(q) if q else plain for q, plain in found}


def _names_changed(
    worktree: str | None, base: str | None, head: str | None
) -> dict[str, str] | None:
    """Path -> status of ``git diff --name-status --no-renames base...head`` of the worktree
    (the paths of ``--name-only``); None when not knowable (no worktree, a missing ref, a
    failing diff)."""
    if not worktree or not base or not head or not os.path.isdir(worktree):
        return None
    try:
        done = subprocess.run(
            ["git", "-C", worktree, "diff", "--name-status", "--no-renames", f"{base}...{head}"],
            capture_output=True, text=True, timeout=GIT_DIFF_TIMEOUT_S, check=False,
        )  # fmt: skip
    except (OSError, subprocess.SubprocessError):
        return None
    if done.returncode != 0:
        return None
    found = {}
    for line in done.stdout.splitlines():
        status, _, path = line.partition("\t")
        if status and path:
            found[path] = status
    return found


def _evidence(
    calls: list[journal.ToolCall], worktree: str, deleted: Collection[str] = ()
) -> set[str]:
    """Paths the transcript shows were looked at: a diff header (``_diff_headers``) in any tool
    result (a large Bash output is persisted to a file the stage then Reads), or a Read whose
    ``file_path`` resolves to ``<worktree>/<path>``. A path in ``deleted`` has no ``+++ b/``
    header, so its ``--- a/<path>`` header counts too."""
    root = os.path.normpath(worktree)
    seen: set[str] = set()
    for call in calls:
        if call.result:
            seen.update(_diff_headers(call.result))
            seen.update(_diff_headers(call.result, old=True) & set(deleted))
        file_path = call.input.get("file_path")
        if call.name == "Read" and isinstance(file_path, str) and os.path.isabs(file_path):
            path = os.path.normpath(file_path)
            if path.startswith(root + os.sep):
                seen.add(os.path.relpath(path, root))
    return seen


def _uncovered(listed: dict[str, str], coverage: list[Any], evidence: set[str]) -> list[str]:
    """Listed paths (path -> git status) without a coverage entry that holds: ``reviewed`` with
    transcript evidence, or ``skipped`` with a reason for a path the branch did not add (an
    added file, a new test in particular, is reviewed as code)."""
    entries = {
        e["path"]: e for e in coverage if isinstance(e, dict) and isinstance(e.get("path"), str)
    }

    def covered(path: str) -> bool:
        entry = entries.get(path, {})
        if entry.get("status") == "skipped":
            reason = entry.get("reason")
            return listed[path] != "A" and isinstance(reason, str) and bool(reason.strip())
        return entry.get("status") == "reviewed" and path in evidence

    return [path for path in listed if not covered(path)]


def _stage_calls(
    engine: TaskEngine, view: TaskView, run: RunLocator, label: str, step: journal.JournalStep
) -> list[journal.ToolCall] | None:
    """The tool calls of a stage's transcript (``journal.step_source``: the live one, else the
    run-store copy); None when there is none."""
    task = view.task
    source = journal.step_source(
        task.cwd or ".", task.session_id, run.ref.run_id if run.ref else None,
        engine.settings.claude_home, step.agent_id, engine.runstore.step_copy_path(task.id, label),
        run.ref.transcript_dir if run.ref else None,
    )  # fmt: skip
    return journal.step_tool_calls(source, step.agent_id)


def _paths_unreviewed(
    engine: TaskEngine,
    view: TaskView,
    run: RunLocator,
    label: str,
    step: journal.JournalStep | None,
) -> list[str] | None:
    """For a review stage, the paths of ``git diff --name-only base...head`` (head: the
    worktree head recorded when the step completed, else the branch) its declared ``coverage``
    and its transcript (``journal.step_source``) do not show as reviewed (``_uncovered``). A
    warning, computed on read; None for other stages and when not knowable (a result without
    ``coverage``, no worktree, no transcript)."""
    if not normalize_stage(label).startswith("review-") or step is None:
        return None
    coverage = step.result.get("coverage") if isinstance(step.result, dict) else None
    if not isinstance(coverage, list):
        return None
    task = view.task
    row = next((s for s in view.steps if s["label"] == label), {})
    listed = _names_changed(task.worktree, task.base_branch, row.get("git_head") or task.branch)
    if listed is None or task.worktree is None:
        return None
    calls = _stage_calls(engine, view, run, label, step)
    if calls is None:
        return None
    deleted = {path for path, status in listed.items() if status == "D"}
    return _uncovered(listed, coverage, _evidence(calls, task.worktree, deleted))


# ``checks`` sources a Bash command in the transcript has to back; ``reused`` and
# ``not_verified`` are never checked.
_CHECKED_SOURCES = ("executed", "cached")


def _squash(text: str) -> str:
    """``text`` with every run of whitespace collapsed to one space, and trimmed."""
    return " ".join(text.split())


def _unbacked(checks: list[Any], commands: list[journal.BashCommand]) -> list[dict[str, str]]:
    """The ``executed`` / ``cached`` entries of ``checks`` that are not sound, each once as
    ``{command, source, reason}`` with the first reason that applies: ``no_matching_command`` (no
    Bash command contains the entry's command; both whitespace-normalised, so an env prefix or
    extra arguments around it still match), ``no_result`` (one does, none with a result), then
    ``zero_tests`` (a backed ``pass`` entry whose ``tests_executed`` is 0). A failed command backs
    a claim too: the stated result is not compared. Any check on the entries goes here, one rule
    per entry."""
    ran = [(_squash(c.command), c.has_result) for c in commands]
    found = []
    for entry in checks:
        command = entry.get("command") if isinstance(entry, dict) else None
        source = entry.get("source") if isinstance(entry, dict) else None
        if source not in _CHECKED_SOURCES or not isinstance(command, str):
            continue
        wanted = _squash(command)
        seen = [done for text, done in ran if wanted and wanted in text]
        if not any(seen):
            reason = "no_result" if seen else "no_matching_command"
        elif _zero_tests(entry):
            reason = "zero_tests"
        else:
            continue
        found.append({"command": command, "source": source, "reason": reason})
    return found


def _zero_tests(entry: dict[str, Any]) -> bool:
    """True for a ``pass`` entry that ran zero tests (``tests_executed`` is the integer 0)."""
    count = entry.get("tests_executed")
    return entry.get("result") == "pass" and type(count) is int and count == 0


def _claims_unverified(
    engine: TaskEngine,
    view: TaskView,
    run: RunLocator,
    label: str,
    step: journal.JournalStep | None,
) -> list[dict[str, str]] | None:
    """For a review or QA stage, the ``checks`` it declared as run here (``executed`` /
    ``cached``) that its transcript (``journal.step_source``) holds no finished Bash command
    for (``_unbacked``), or that claim a passing run of zero tests; ``[]`` when none. A warning,
    computed on read; None for other stages and when not knowable (a result without a ``checks``
    list, no transcript)."""
    stage = normalize_stage(label)
    if not (stage.startswith("review-") or stage == "qa") or step is None:
        return None
    checks = step.result.get("checks") if isinstance(step.result, dict) else None
    if not isinstance(checks, list):
        return None
    calls = _stage_calls(engine, view, run, label, step)
    if calls is None:
        return None
    return _unbacked(checks, journal.bash_commands(calls))


async def _files_changed(db: aiosqlite.Connection, task_id: str, label: str) -> Any:
    """The step's ``git diff --name-status`` since the previous completed step, measured by the
    server (never the stage's own claim); None when not knowable or not measured."""
    async with db.execute(
        "SELECT files_changed_json FROM steps WHERE task_id = ? AND label = ?", (task_id, label)
    ) as cur:
        row = await cur.fetchone()
    raw = row["files_changed_json"] if row is not None else None
    return json.loads(raw) if raw else None


async def stage_transcript(
    engine: TaskEngine,
    db: aiosqlite.Connection,
    task_id: str,
    label: str,
    cursor: str | None,
    limit: int,
) -> dict[str, Any]:
    """The stage transcript as the logs pager serves it (source ``step:<label>``). A stage the
    journal does not hold (pruned, or not yet started there) has no entries: ``transcript`` is
    the pruned marker or null."""
    view = await _view(db, task_id)

    def locate() -> tuple[bool, bool]:  # streams are parsed here: off the event loop
        run = RunLocator(engine, view)
        return _known_label(view, run, label), any(s.label == label for s in run.steps())

    known, journaled = await asyncio.to_thread(locate)
    if not known:
        raise NotFound(f"stage {label} of task {task_id} not found")
    if not journaled:
        pruned = debug.pruned(engine, view)
        return {"entries": [], "next_cursor": None, "done": view.terminal,
                "transcript": _gone(pruned)}  # fmt: skip
    page: dict[str, Any] = await debug.task_logs(
        engine, task_id, f"step:{label}", cursor, limit, db=db
    )
    if "error" in page and page.get("status") != "not_found":
        raise QueryError(str(page["error"]))
    return page
