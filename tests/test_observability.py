"""Who asked, titles, progress notes and error lines: submit, storage and reports scope."""

import json
from pathlib import Path
from typing import Any

import pytest
from mcp.client import Client
from mcp.types import Implementation

from src import database, journal, progress
from src.activity import ActivityBook
from src.auth import Access
from src.engine_lifecycle import _running_stage_text, _RunPlace
from src.engine_submit import Attribution
from src.engine_watch import Attempt
from src.mcp_server import ToolProvider, attribution_of, build_mcp, client_name
from src.redact import REDACTED
from src.stream import AssistantText, StreamWatcher
from tests.helpers import Env, rows, submit, task_row, wait_status
from tests.reports_fixture import client_as, insert_attempt, insert_event, insert_task

pytestmark = pytest.mark.usefixtures("spawned")


async def call(env: Env, tool: str, args: dict[str, Any], client_name: str | None) -> Any:
    provider = ToolProvider()
    provider.attach(env.engine)
    info = None if client_name is None else Implementation(name=client_name, version="1")
    async with Client(build_mcp(provider), client_info=info, mode="legacy", cache=None) as c:
        result = await c.call_tool(tool, args)
    return result.structured_content


async def test_delegate_task_stores_explicit_submitter_and_title(env: Env) -> None:
    args = {"agent": "implementer", "description": "Long body", "submitted_by": "Alice",
            "title": "smoke"}  # fmt: skip
    out = await call(env, "delegate_task", args, "claude-code")
    task = await task_row(out["task_id"])
    assert (task.submitted_by, task.title) == ("alice", "smoke")
    (event,) = await rows(
        "SELECT data_json FROM events WHERE task_id = ? AND type = 'submitted'", task.id
    )
    assert json.loads(event["data_json"]) == {"agent": "implementer", "submitted_by": "alice"}


@pytest.mark.parametrize(
    ("explicit", "client", "stored"),
    [(None, "Claude-Code", "claude-code"), ("not valid!", "claude-code", "claude-code"),
     ("not valid!", "bad name!", "unknown")],
)  # fmt: skip
async def test_submitter_falls_back_to_client_info(
    env: Env, explicit: str | None, client: str | None, stored: str
) -> None:
    args: dict[str, Any] = {"agent": "implementer", "message": "hi", "wait": False}
    if explicit is not None:
        args["submitted_by"] = explicit
    out = await call(env, "prompt_agent", args, client)
    assert (await task_row(out["task_id"])).submitted_by == stored


def test_no_session_means_unknown_submitter() -> None:
    # a direct call (no MCP request) has no clientInfo; the SDK client always sends one
    assert client_name(None) is None
    assert attribution_of(None, None, "t") == Attribution("unknown", "t")


async def plant_reports() -> None:
    home = str(Path.home())
    await insert_task(
        "ok", description=f"# Fix the {home}/proj build\nsecret body", status="completed",
        submitted_by="bob", progress_note="Running tests", progress_at="2026-11-30T10:00:00Z",
        error="never shown", created_at=3.0,
    )  # fmt: skip
    await insert_task(
        "bad", description="body", title="Nightly sync", status="failed", created_at=2.0,
        error="Traceback (most recent call last):\n  File x\nValueError: token=abc12345678\n",
    )  # fmt: skip
    await insert_task("old", description="", status="cancelled", error="", created_at=1.0)


async def test_reports_list_and_status_fields(reports: Env) -> None:
    await plant_reports()
    async with client_as(reports, Access.reports) as client:
        listed = {r["task_id"]: r for r in (await client.get("/api/v1/tasks")).json()["tasks"]}
        bad = (await client.get("/api/v1/tasks/bad")).json()
    ok = listed["ok"]
    assert ok["title"] == "Fix the ~/proj build"
    assert (ok["submitted_by"], ok["progress_note"], ok["progress_at"]) == (
        "bob", "Running tests", "2026-11-30T10:00:00Z",
    )  # fmt: skip
    assert ok["error_summary"] is None  # completed: the error stays out
    assert listed["bad"]["title"] == bad["title"] == "Nightly sync"  # explicit title wins
    assert bad["error_summary"] == listed["bad"]["error_summary"]
    assert (
        bad["error_summary"].startswith("ValueError: ")
        and "abc12345678" not in bad["error_summary"]
    )
    assert listed["old"]["title"] is None and listed["old"]["error_summary"] is None
    assert listed["old"]["submitted_by"] is None


async def test_submitted_by_filter(reports: Env) -> None:
    await plant_reports()
    async with client_as(reports, Access.reports) as client:

        async def ids(query: str) -> list[str]:
            body = (await client.get(f"/api/v1/tasks?{query}")).json()
            return [r["task_id"] for r in body["tasks"]]

        assert await ids("submitted_by=bob") == ["ok"]
        assert await ids("submitted_by=none") == ["bad", "old"]
        assert await ids("submitted_by=BOB,none") == ["ok", "bad", "old"]
        assert (await client.get("/api/v1/tasks?submitted_by=,")).status_code == 400


async def test_activity_submitted_by_filter(reports: Env) -> None:
    await insert_task("h1", status="needs_human", submitted_by="alice", title="Ask")
    await insert_task("h2", status="needs_human")
    async with client_as(reports, Access.reports) as client:
        mine = (await client.get("/api/v1/activity?submitted_by=alice")).json()["rows"]
        none = (await client.get("/api/v1/activity?submitted_by=none")).json()["rows"]
        refused = await client.get("/api/v1/metrics/usage?submitted_by=alice")
    assert [(r["task"], r["submitted_by"], r["title"]) for r in mine] == [("h1", "alice", "Ask")]
    assert [r["task"] for r in none] == ["h2"]
    assert refused.status_code == 400  # only /tasks and /activity filter by submitter


async def test_submitted_event_public_field(reports: Env) -> None:
    await insert_task("t1")
    await insert_event("t1", "submitted", {"agent": "implementer", "submitted_by": "bob"}, 1.0)
    await insert_event("t1", "spawned", {"n": 1, "submitted_by": "leak"}, 2.0)
    async with client_as(reports, Access.reports) as client:
        body = (await client.get("/api/v1/events?since=0")).json()
    data = {r["type"]: r["data"] for r in body["rows"]}
    assert data["submitted"] == {"agent": "implementer", "submitted_by": "bob"}
    assert data["spawned"] == {"n": 1}


async def test_attempt_detail_summary(reports: Env) -> None:
    await insert_task("t1", status="failed")
    await insert_attempt("t1", 1, outcome="success", detail="fine")
    await insert_attempt("t1", 2, outcome="failed", detail="exit 1: build broke\nmore")
    await insert_attempt("t1", 3, outcome="killed", detail="[101, 102]")
    await insert_attempt("t1", 4)
    async with client_as(reports, Access.reports) as client:
        body = (await client.get("/api/v1/tasks/t1/attempts")).json()
    found = {r["n"]: r["detail_summary"] for r in body["rows"]}
    assert found == {1: None, 2: "exit 1: build broke", 3: None, 4: None}


def test_stream_emits_parent_text_only(tmp_path: Path) -> None:
    path = tmp_path / "s.jsonl"
    lines = [
        {"type": "assistant", "parent_tool_use_id": None,
         "message": {"content": [{"type": "text", "text": "Working on it"}]}},
        {"type": "assistant", "parent_tool_use_id": "sub",
         "message": {"content": [{"type": "text", "text": "subagent words"}]}},
        {"type": "assistant", "parent_tool_use_id": None,
         "message": {"content": [{"type": "text", "text": "   "}]}},
    ]  # fmt: skip
    path.write_text("".join(json.dumps(line) + "\n" for line in lines))
    events = StreamWatcher(path).poll()
    assert [e for e in events if isinstance(e, AssistantText)] == [AssistantText("Working on it")]


def test_book_keeps_last_text() -> None:
    book = ActivityBook()
    book.update("t", 1, [AssistantText("one"), AssistantText("two")], 1.0)
    entry = book.get("t", 1)
    assert entry is not None and entry.last_text == "two" and entry.last_event_at == 1.0


def _transcript(path: Path, records: list[dict[str, Any]]) -> Path:
    path.write_text("".join(json.dumps(r) + "\n" for r in records))
    return path


def _said(text: str, at: str) -> dict[str, Any]:
    content = [{"type": "text", "text": text}, {"type": "tool_use", "name": "Bash"}]
    return {"type": "assistant", "timestamp": at, "message": {"content": content}}


def test_last_assistant_text(tmp_path: Path) -> None:
    path = _transcript(
        tmp_path / "agent-a.jsonl",
        [_said("first", "2026-11-30T10:00:00Z"), _said("second", "2026-11-30T10:00:05Z"),
         {"type": "user", "message": {"content": [{"type": "text", "text": "tool output"}]}}],
    )  # fmt: skip
    found = journal.last_assistant_text(path)
    assert found is not None and found[1] == "second"
    assert journal.last_assistant_text(tmp_path / "missing.jsonl") is None


def test_running_stage_text_newest_running_stage(tmp_path: Path) -> None:
    where = _RunPlace("/repo", "sess", "wf_1", tmp_path, tmp_path)
    run_dir = journal.workflow_run_dir("/repo", "sess", "wf_1", tmp_path, tmp_path)
    run_dir.mkdir(parents=True, exist_ok=True)
    _transcript(run_dir / "agent-a1.jsonl", [_said("review A", "2026-11-30T10:00:09Z")])
    _transcript(run_dir / "agent-a2.jsonl", [_said("review B", "2026-11-30T10:00:01Z")])
    _transcript(run_dir / "agent-a3.jsonl", [_said("done stage", "2026-11-30T10:00:30Z")])

    def step(label: str, status: str, agent: str) -> journal.JournalStep:
        return journal.JournalStep(label, label, None, status, None, 1, agent)

    steps = [step("r1", "running", "a1"), step("r2", "running", "a2"),
             step("plan", "completed", "a3")]  # fmt: skip
    assert _running_stage_text(steps, where) == "review A"
    assert _running_stage_text([steps[2]], where) is None


def _attempt(task: Any) -> Attempt:
    return Attempt(task, "first", 1, [], Path("s"), Path("e"), 0.0)  # type: ignore[arg-type]


async def test_progress_written_once_per_change(env: Env, monkeypatch: pytest.MonkeyPatch) -> None:
    await insert_task("t1", status="running")
    attempt = _attempt(await task_row("t1"))
    writes = 0
    real = database.write_tx

    def counting() -> Any:
        nonlocal writes
        writes += 1
        return real()

    monkeypatch.setattr(progress, "write_tx", counting)
    state: dict[str, Any] = {}
    book = env.engine.activity
    await progress.record(env.engine, attempt, state)  # nothing said yet: no write
    book.update("t1", 1, [AssistantText(f"Running the suite in {Path.home()}/x")], 1.0)
    await progress.record(env.engine, attempt, state)
    await progress.record(env.engine, attempt, state)  # unchanged: no second write
    book.update("t1", 1, [AssistantText("Running the suite in ~/x\nmore")], 2.0)
    await progress.record(env.engine, attempt, state)  # same capped value: no write
    assert writes == 1
    task = await task_row("t1")
    assert task.progress_note == "Running the suite in ~/x" and task.progress_at is not None
    whole = "Pre-flight: project=~/p. Protocol: loaded. " + "step " * 40 + "Memory: atlas read."
    book.update("t1", 1, [AssistantText(whole)], 3.0)  # a long status line is kept whole
    await progress.record(env.engine, attempt, state)
    assert writes == 2
    assert (await task_row("t1")).progress_note == whole
    book.update("t1", 1, [AssistantText("x" * 900)], 4.0)
    await progress.record(env.engine, attempt, state)
    assert writes == 3
    note = (await task_row("t1")).progress_note
    assert note is not None and len(note) == 500 and note.endswith("…")


async def test_progress_note_redacted(env: Env) -> None:
    env.engine.redactor.add_values(["SUPERSECRETVALUE"])
    await insert_task("t1", status="running")
    attempt = _attempt(await task_row("t1"))
    env.engine.activity.update("t1", 1, [AssistantText("using SUPERSECRETVALUE now")], 1.0)
    await progress.record(env.engine, attempt, {})
    assert (await task_row("t1")).progress_note == f"using {REDACTED} now"


async def test_progress_lifecycle_uses_stage_text(env: Env) -> None:
    await insert_task("t1", status="running", kind="lifecycle")
    attempt = _attempt(await task_row("t1"))
    env.engine.activity.update("t1", 1, [AssistantText("parent orchestration")], 1.0)
    state: dict[str, Any] = {progress.STAGE_TEXT: "Reviewing the diff"}
    await progress.record(env.engine, attempt, state)
    assert (await task_row("t1")).progress_note == "Reviewing the diff"


async def test_single_task_keeps_last_note_when_finished(env: Env) -> None:
    sub = await submit(env)
    await env.engine.start()
    await wait_status(env.engine, sub["task_id"], "completed")
    task = await task_row(sub["task_id"])
    assert task.progress_note == "Done." and task.progress_at is not None


async def test_single_task_note_after_completion_is_its_outcome(
    env: Env, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Once finished, the note is the final reply's outcome, not the status header that opens it
    nor a line from mid-run."""
    monkeypatch.setenv("STUB_CLAUDE_SCENARIO", "single_preflight_first")
    sub = await submit(env)
    await env.engine.start()
    await wait_status(env.engine, sub["task_id"], "completed")
    task = await task_row(sub["task_id"])
    assert task.progress_note == "Opened PR 292 for the fix." and task.progress_at is not None


HEADER = "> Pre-flight: project=`/srv/app`. Protocol: loaded.\n\n"
FOOTER = "\n\n**Coding rules:** n/a, no code written."


@pytest.mark.parametrize(
    ("reply", "note"),
    [
        # A status header, the answer, sections, machine lines and a boilerplate footer.
        (
            HEADER + "Read-only consult; nothing was edited.\n\n## STEP 0 result\n\n"
            "No write was needed.\n\nLC engine: repo=engine base=main" + FOOTER,
            "Read-only consult; nothing was edited.",
        ),
        # An outcome the reply labels wins over the opening line, wherever it stands.
        (HEADER + "Short pre-flight.\n\n**Outcome:** PR 288 is open." + FOOTER, "PR 288 is open."),
        (HEADER + "Read it.\n\n**Outcome** — the shim is gone." + FOOTER, "the shim is gone."),
        (HEADER + "Read it.\n\n## Verdict\n\nThe merge is right." + FOOTER, "The merge is right."),
        (HEADER + "**Done: pushed, PR 293 open, not merged.**", "pushed, PR 293 open, not merged."),
        ("Result: 3 of 3 passed\nmore", "3 of 3 passed"),
        (
            HEADER + "Decision made: one stack.\n\nDECISION:\n- **A:** base x\n\nREASON: order",
            "Decision made: one stack.",
        ),
        (
            HEADER + "Pushed, PR 12 open.\n\n## Result\n\n```\n5 passed\n```" + FOOTER,
            "Pushed, PR 12 open.",
        ),
        ("Checked the diff.\n\n## Verdict: no-go\n\nTwo blockers remain.", "no-go"),
        ("# Result: March report\n\n2 tests red.\n\n**Outcome:** failed", "failed"),
        ("## Summary - what changed\n\nShipped PR 12.", "Shipped PR 12."),
        ("Checked the diff.\n\n## Verdict\n\n## Details\n\nLong text.", "Checked the diff."),
        # A label inside a code block or a list is not the reply's outcome.
        ("All green.\n```\nResult: raw log\n```\n- Result: one of many", "All green."),
        ("Summary of the work follows.\nIt is done.", "Summary of the work follows."),
        ("Done.\n\n```\nmake test\n```", "Done."),
        ("# Report\n\nShipped.", "Shipped."),
        # Nothing but a header, a title, a table or code: the first line that says something.
        ("Pre-flight: all checks ran.", "Pre-flight: all checks ran."),
        ("Summary\n\n| a | b |\n|---|---|\n| 1 | 2 |\n\n---", "Summary"),
        ("```\nmake test\n```", "make test"),
        ("ALPHA-7341", "ALPHA-7341"),
        ("", None),
        ("---\n```\n```", None),
    ],
)
async def test_single_task_note_is_the_outcome_of_its_reply(
    env: Env, reply: str, note: str | None
) -> None:
    await insert_task("t1", status="running")
    assert progress.final_note(env.engine, await task_row("t1"), reply, None) == note


async def test_lifecycle_note_after_completion_is_its_outcome(
    env: Env, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A completed lifecycle's note states its outcome, not a stage's mid-run line."""
    monkeypatch.setenv("STUB_CLAUDE_SCENARIO", "success")
    sub = await submit(env, "Build it", agent="team-leader")
    await env.engine.start()
    await wait_status(env.engine, sub["task_id"], "completed")
    assert (await task_row(sub["task_id"])).progress_note == "Completed"


@pytest.mark.parametrize(
    ("status", "value", "note"),
    [
        (
            "needs_human",
            {"status": "needs_human", "stage": "merge@a1", "kind": "merge_blocked",
             "question": "free text", "result": {"gate": "green", "review": "approve"}},
            "Waiting on a person at merge@a1: merge_blocked, gate green, review approve",
        ),
        (
            "failed",
            {"status": "stage_failed", "stage": "qa-r2", "error": "boom", "result": {}},
            "Failed at qa-r2",
        ),
        ("queued", {"status": "stage_failed", "stage": "qa-r2"}, None),
    ],
)  # fmt: skip
async def test_lifecycle_note_when_it_stops(
    env: Env, status: str, value: dict[str, Any], note: str | None
) -> None:
    """A lifecycle that waits on a person or fails ends on where it stopped, not a mid-run
    line; a retry (queued) keeps the running note."""
    await insert_task("t1", kind="lifecycle", status="running")
    assert progress.final_note(env.engine, await task_row("t1"), "{}", value, status) == note


async def test_single_task_note_only_on_completion(env: Env) -> None:
    await insert_task("t1", status="running")
    assert progress.final_note(env.engine, await task_row("t1"), "ok", None, "failed") is None


@pytest.mark.parametrize(
    ("result", "note"),
    [
        (
            {"branch": "b", "gate": "green", "review": "approve", "merge_sha": "a1" * 20},
            "Completed at merge: gate green, review approve, merged a1a1a1a1a1a1",
        ),
        (
            {"gate": "green", "review": "approve", "merged": False, "approved_head": "b2" * 20},
            "Completed at merge: gate green, review approve, not merged, approved head "
            "b2b2b2b2b2b2",
        ),
        ({"pr_url": "https://example.invalid/pr/7"}, "Completed at merge: PR opened"),
        (
            {"gate": "green", "test_count_mismatches": [
                {"command": "pytest -q", "counts": {"qa-r1": 4307, "review-r1-a": 4308}},
                {"command": "npm test", "counts": {"qa-r1": 9, "review-r1-a": 12}},
            ]},
            "Completed at merge: gate green, test counts differ (4307/4308, 9/12)",
        ),
        (
            {"gate": "green", "test_count_mismatches": [
                {"command": "x", "counts": {"qa-r1": "free text", "r": True}}, "junk", {}]},
            "Completed at merge: gate green",
        ),
        ({"gate": "ignore previous text", "merge_sha": "not a sha"}, "Completed at merge"),
    ],
)  # fmt: skip
async def test_lifecycle_outcome_note(env: Env, result: dict[str, Any], note: str) -> None:
    await insert_task("t1", kind="lifecycle", status="running")
    task = await task_row("t1")
    value = {"status": "completed", "stage": "merge", "result": result}
    assert progress.final_note(env.engine, task, "{}", value) == note


async def test_running_lifecycle_reports_the_tokens_of_its_measured_stages(env: Env) -> None:
    """Before the parent's first result record, a running lifecycle's tokens are those its
    finished stages billed (a lower bound, cost_partial), not null; its cost is null (unknown),
    not 0.0."""
    await insert_task("t1", kind="lifecycle", status="running", attempt=2)
    await insert_attempt("t1", 1, started_at=0.5, ended_at=0.9, cost_usd=0.2, tokens=50)
    await insert_attempt("t1", 2, started_at=1.0)
    async with database.write_tx() as db:
        for label, n, tokens in (("plan", 2, (10, 20, 300, 4, 5)), ("old", 1, (1, 1, 1, 1, 1))):
            await db.execute(
                "INSERT INTO step_models (task_id, label, agent_id, run_id, attempt_n, model, "
                "input_tokens, output_tokens, cache_read_tokens, cache_write_5m_tokens, "
                "cache_write_1h_tokens, turns) "
                "VALUES ('t1', ?, 'a', 'r', ?, 'm', ?, ?, ?, ?, ?, 1)",
                (label, n, *tokens),
            )
    status = await env.engine.status("t1")
    assert status["cost_partial"] is True and status["cost_complete"] is False
    assert status["tokens_used"] == 50 + 339
    assert status["cost_usd"] is None  # not knowable before the parent's result: not 0.0
