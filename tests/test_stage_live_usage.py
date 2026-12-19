"""A lifecycle's tokens move while a stage runs, and a completed stage's numbers are final when its
status says completed: read from the stage transcript at each mirror tick, not from the workflow's
run file, which Claude Code writes only when the whole workflow ends."""

import json
import time
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import pytest

from src import engine_lifecycle
from src.auth import Access
from src.database import write_tx
from src.engine_watch import Attempt
from src.journal import workflow_run_dir
from tests.helpers import Env, rows, task_row
from tests.reports_fixture import client_as, insert_attempt, insert_step, insert_task

TASK, SESSION, RUN = "t1", "sess", "wf_run"


class LiveRun:
    """A workflow run on disk, written as Claude Code writes it while it runs."""

    def __init__(self, env: Env) -> None:
        self.env = env
        self.dir = workflow_run_dir(str(env.repo), SESSION, RUN, env.settings.claude_home, None)
        self.dir.mkdir(parents=True)
        self.state: dict[str, Any] = {}

    def journal(self, kind: str, label: str, agent: str, **extra: Any) -> None:
        record = {"type": kind, "key": f"k-{agent}", "agentId": agent, "label": label, **extra}
        self._append(self.dir / "journal.jsonl", record)

    def turn(self, agent: str, msg_id: str, context: int, output: int, *tools: str) -> None:
        blocks = [
            {"type": "tool_use", "id": f"{msg_id}-{i}", "name": name, "input": {}}
            for i, name in enumerate(tools)
        ]
        usage = {"input_tokens": 10, "cache_read_input_tokens": context - 10,
                 "output_tokens": output}  # fmt: skip
        message = {"id": msg_id, "model": "m", "usage": usage, "content": blocks}
        record = {
            "type": "assistant", "agentId": agent, "message": message,
            "timestamp": datetime.now(UTC).isoformat().replace("+00:00", "Z"),
        }  # fmt: skip
        self._append(self.dir / f"agent-{agent}.jsonl", record)

    def run_file(self, *entries: dict[str, Any]) -> None:
        """Written once the workflow ended, with the progress entries of every stage."""
        path = self.dir.parents[2] / "workflows" / f"{RUN}.json"
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(
            json.dumps({"runId": RUN, "status": "completed", "workflowProgress": list(entries)})
        )

    @staticmethod
    def _append(path: Path, record: dict[str, Any]) -> None:
        with path.open("a") as fh:
            fh.write(json.dumps(record) + "\n")

    async def mirror(self, *, final: bool = False, n: int = 1) -> None:
        task = await task_row(TASK)
        attempt = Attempt(task, "first", n, [], Path("s"), Path("e"), 0.0)  # type: ignore[arg-type]
        await engine_lifecycle._mirror(self.env.engine, attempt, self.state, final)

    async def tokens(self) -> int | None:
        found: int | None = (await self.env.engine.status(TASK))["tokens_used"]
        return found


@pytest.fixture
async def run(env: Env) -> LiveRun:
    await insert_task(
        TASK, kind="lifecycle", status="running", cwd=str(env.repo), session_id=SESSION,
        run_id=RUN, attempt=1, created_at=time.time(), started_at=time.time(),
    )  # fmt: skip
    await insert_attempt(TASK, 1, started_at=time.time() - 60)
    return LiveRun(env)


async def step(label: str) -> dict[str, Any]:
    (row,) = await rows("SELECT * FROM steps WHERE task_id = ? AND label = ?", TASK, label)
    return dict(row)


# -- X-N1 ---------------------------------------------------------------------------------------
async def test_task_tokens_grow_while_one_stage_runs(run: LiveRun) -> None:
    run.journal("started", "plan", "a1")
    run.turn("a1", "p1", 1000, 100, "Read")
    run.journal("result", "plan", "a1", result={"steps": []})
    run.journal("started", "implement", "a2")
    await run.mirror()
    after_plan = await run.tokens()
    assert after_plan == 1100
    run.turn("a2", "i1", 2000, 50, "Bash")
    await run.mirror()
    assert await run.tokens() == 1100 + 2050
    run.turn("a2", "i2", 3000, 70, "Edit")
    await run.mirror()
    assert await run.tokens() == 1100 + 2050 + 3070
    running = await step("implement")
    assert running["status"] == "running"
    assert (running["billed_input_tokens"], running["turns"]) == (20, 2)
    await run.mirror()  # nothing new: nothing counted twice
    assert await run.tokens() == 1100 + 2050 + 3070


async def test_a_completed_stage_is_not_counted_twice(run: LiveRun) -> None:
    run.journal("started", "implement", "a2")
    run.turn("a2", "i1", 2000, 50, "Bash")
    await run.mirror()
    run.turn("a2", "i2", 3000, 70, "StructuredOutput")
    run.journal("result", "implement", "a2", result={})
    await run.mirror()
    assert await run.tokens() == 2050 + 3070
    await run.mirror(final=True)
    assert await run.tokens() == 2050 + 3070


async def test_a_repeated_turn_record_is_billed_once(run: LiveRun) -> None:
    """The transcript repeats a turn per content block; the last record of it counts."""
    run.journal("started", "implement", "a2")
    run.turn("a2", "i1", 2000, 1, "Bash")
    await run.mirror()
    run.turn("a2", "i1", 2000, 50, "Bash")  # the same turn, its output now complete
    await run.mirror()
    assert await run.tokens() == 2050


async def test_a_running_stage_does_not_hide_the_cost_of_finished_ones(
    reports: Env, run: LiveRun
) -> None:
    """``/metrics/stages``: only a finished stage of unknown cost makes a sum unknown; a running
    one, its attempt not costed yet, does not."""
    now = time.time()
    await insert_task("done", kind="lifecycle", status="completed", run_id="wf_d", created_at=now)
    await insert_attempt("done", 1, started_at=now - 60, ended_at=now, cost_usd=0.5, tokens=110)
    await insert_step("done", "plan", status="completed", model="m", finished_at=now - 1,
                      billed_output_tokens=10)  # fmt: skip
    async with write_tx() as db:
        await db.execute(
            "INSERT INTO step_models VALUES ('done', 'plan', 'd1', 'wf_d', 1, 'm', "
            "100, 10, 0, 0, 0, 1)"
        )
        await db.execute(
            "INSERT INTO attempt_models (task_id, n, model, input_tokens, output_tokens, "
            "cache_read_tokens, cache_write_tokens, cost_usd) "
            "VALUES ('done', 1, 'm', 100, 10, 0, 0, 0.5)"
        )
    run.journal("started", "implement", "a2")
    run.turn("a2", "i1", 2000, 50, "Bash")
    await run.mirror()
    async with client_as(reports, Access.reports) as client:
        (row,) = (await client.get(f"/api/v1/metrics/stages?since={now - 3600}")).json()["rows"]
    assert row["billed_output_tokens"] == 10 + 50
    assert (row["estimated_cost_usd"], row["cost_basis"]) == (0.5, "exact")


@pytest.mark.parametrize(("costed", "estimate"), [("none", 0.3), ("one model", None), ("all", 0.8)])
async def test_a_killed_run_of_a_stage_does_not_hide_the_cost_of_its_rerun(
    reports: Env, run: LiveRun, costed: str, estimate: float | None
) -> None:
    """Attempt 1 dies in ``implement``; attempt 2 runs it again. Attempt 1's share counts when its
    cost is known, is left out when the attempt reported none, and makes the stage's unknown when
    the cost of only some of its models is known."""
    run.journal("started", "implement", "a1")
    run.turn("a1", "x1", 1000, 100, "Bash")
    await run.mirror()
    now = time.time()
    async with write_tx() as db:
        await db.execute("UPDATE attempts SET ended_at = ? WHERE task_id = ?", (now, TASK))
        await db.execute("UPDATE tasks SET attempt = 2 WHERE id = ?", (TASK,))
    await insert_attempt(TASK, 2, started_at=now)
    run.journal("started", "implement", "a2")
    run.turn("a2", "y1", 2000, 50, "Bash")
    run.journal("result", "implement", "a2", result={})
    await run.mirror(final=True, n=2)
    async with write_tx() as db:
        for n, cost, usage in ((1, 0.5, (10, 100, 990)), (2, 0.3, (10, 50, 1990))):
            if n == 1 and costed == "none":
                continue
            await db.execute(
                "INSERT INTO attempt_models (task_id, n, model, input_tokens, output_tokens, "
                "cache_read_tokens, cache_write_tokens, cost_usd) "
                "VALUES (?, ?, 'm', ?, ?, ?, 0, ?)",
                (TASK, n, *usage, cost),
            )
        if costed == "one model":
            await db.execute(
                "INSERT INTO step_models "
                "VALUES (?, 'implement', 'a1', ?, 1, 'm2', 5, 5, 0, 0, 0, 1)",
                (TASK, RUN),
            )
            await db.execute(
                "INSERT INTO attempt_models (task_id, n, model, input_tokens, output_tokens, "
                "cache_read_tokens, cache_write_tokens, cost_usd) "
                "VALUES (?, 1, 'm2', 5, 5, 0, 0, NULL)",
                (TASK,),
            )
    async with client_as(reports, Access.reports) as client:
        (row,) = (await client.get(f"/api/v1/tasks/{TASK}/stages")).json()["rows"]
    assert row["billed_output_tokens"] == 150  # both runs' tokens, always
    assert row["estimated_cost_usd"] == (None if estimate is None else pytest.approx(estimate))
    assert row["cost_basis"] == (None if estimate is None else "exact")


# -- X-N2 ---------------------------------------------------------------------------------------
async def test_a_completed_stage_has_its_numbers_at_once(run: LiveRun) -> None:
    """A fast stage (setup) never seen running: no run file exists yet."""
    run.journal("started", "setup", "a0")
    run.turn("a0", "s1", 23000, 20, "Bash")
    run.turn("a0", "s2", 23500, 30, "StructuredOutput")
    run.journal("result", "setup", "a0", result={"exit_code": 0})
    await run.mirror()
    row = await step("setup")
    assert row["status"] == "completed"
    assert (row["stage_tokens"], row["tool_calls"], row["last_tool"]) == (23500, 2, "Bash")
    assert row["billed_output_tokens"] == 50 and row["duration_s"] is not None


async def test_completion_replaces_the_last_running_reading(run: LiveRun) -> None:
    run.journal("started", "plan", "a1")
    run.turn("a1", "p1", 1000, 100, "Read")
    await run.mirror()
    run.turn("a1", "p2", 4000, 100, "StructuredOutput")
    run.journal("result", "plan", "a1", result={})
    await run.mirror()
    row = await step("plan")
    assert (row["status"], row["stage_tokens"], row["tool_calls"]) == ("completed", 4000, 2)


async def test_a_last_turn_written_after_the_result_is_picked_up(run: LiveRun) -> None:
    """The journal can mark a stage completed before its transcript's last turn is written."""
    run.journal("started", "plan", "a1")
    run.turn("a1", "p1", 1000, 100, "Read")
    run.journal("result", "plan", "a1", result={})
    await run.mirror()
    run.turn("a1", "p2", 4000, 100, "StructuredOutput")
    await run.mirror()
    row = await step("plan")
    assert (row["stage_tokens"], row["tool_calls"], row["turns"]) == (4000, 2, 2)
    assert await run.tokens() == 1100 + 4100


async def test_the_end_of_the_workflow_does_not_revise_a_completed_stage(run: LiveRun) -> None:
    run.journal("started", "plan", "a1")
    run.turn("a1", "p1", 4000, 100, "Read", "StructuredOutput")
    run.journal("result", "plan", "a1", result={})
    await run.mirror()
    before = await step("plan")
    entry = {"label": "plan", "agentId": "a1", "agentType": "lead", "model": "m", "tokens": 4077,
             "toolCalls": 3, "lastToolName": "StructuredOutput"}  # fmt: skip
    run.run_file(entry)
    for final in (False, True):
        await run.mirror(final=final)
        after = await step("plan")
        for column in ("stage_tokens", "tool_calls", "billed_output_tokens", "turns"):
            assert after[column] == before[column], (column, final)
    assert after["agent_type"] == "lead"  # what the transcript lacks still comes from it


async def test_numbers_fall_back_to_the_run_file_without_a_transcript(run: LiveRun) -> None:
    run.journal("started", "plan", "a1")
    run.journal("result", "plan", "a1", result={})
    run.run_file({"label": "plan", "agentId": "a1", "tokens": 4077, "toolCalls": 3})
    await run.mirror(final=True)
    row = await step("plan")
    assert (row["stage_tokens"], row["tool_calls"]) == (4077, 3)


async def test_stages_endpoint_never_shows_a_completed_stage_without_tokens(
    reports: Env, run: LiveRun
) -> None:
    run.journal("started", "setup", "a0")
    run.turn("a0", "s1", 23000, 20, "Bash")
    run.journal("result", "setup", "a0", result={"exit_code": 0})
    await run.mirror()
    async with client_as(reports, Access.reports) as client:
        (row,) = (await client.get(f"/api/v1/tasks/{TASK}/stages")).json()["rows"]
    assert row["status"] == "completed" and row["stage_tokens"] == 23000
    assert row["estimated_cost_usd"] is None  # known only once the attempt's cost is
