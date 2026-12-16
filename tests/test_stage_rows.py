"""What a lifecycle step row says between mirror ticks: the last real tool once the stage ends
and a running stage's duration when no transcript measures it."""

import time

from src.database import write_tx
from src.engine_lifecycle import RESULT_TOOL, _upsert
from src.journal import JournalStep
from src.stages import StageNumbers
from tests.helpers import Env
from tests.reports_fixture import insert_task


def _step(status: str, agent_id: str | None = "agent-1", label: str = "implement") -> JournalStep:
    return JournalStep(label, label, None, status, None, 1, agent_id)


async def _row(task_id: str, label: str) -> dict[str, object]:
    async with write_tx() as db:
        async with db.execute(
            "SELECT * FROM steps WHERE task_id = ? AND label = ?", (task_id, label)
        ) as cur:
            found = await cur.fetchone()
    assert found is not None
    return dict(found)


async def test_a_finished_stage_keeps_its_last_real_tool(env: Env) -> None:
    await insert_task("t1", kind="lifecycle", status="running")
    live = StageNumbers(None, None, 900, 4, "Bash", 30.0, None)
    async with write_tx() as db:
        await _upsert(db, "t1", 1, _step("running"), None, [], (None, None), live=live)
    running = await _row("t1", "implement")
    assert running["last_tool"] == "Bash"
    entry = {"label": "implement", "agentId": "agent-1", "lastToolName": RESULT_TOOL,
             "toolCalls": 5, "durationMs": 31000}  # fmt: skip
    async with write_tx() as db:
        await _upsert(db, "t1", 1, _step("completed"), running, [entry], (None, None))
    done = await _row("t1", "implement")
    assert done["status"] == "completed" and done["last_tool"] == "Bash"
    assert done["tool_calls"] == 5 and done["duration_s"] == 31.0


async def test_a_stage_whose_only_tool_was_the_result_has_no_last_tool(env: Env) -> None:
    await insert_task("t1", kind="lifecycle", status="running")
    entry = {"label": "plan", "agentId": "agent-1", "lastToolName": RESULT_TOOL}
    async with write_tx() as db:
        await _upsert(db, "t1", 1, _step("completed", label="plan"), None, [entry], (None, None))
    assert (await _row("t1", "plan"))["last_tool"] is None


async def test_a_running_script_stage_has_a_duration(env: Env) -> None:
    """Setup runs as a script stage the transcript reader does not measure; its row still
    counts the time since it started."""
    await insert_task("t1", kind="lifecycle", status="running")
    started = time.time() - 12.0
    async with write_tx() as db:
        await _upsert(
            db, "t1", 1, _step("running", agent_id=None, label="setup"), None, [], (None, None),
            measured=(started, None),
        )  # fmt: skip
    duration = (await _row("t1", "setup"))["duration_s"]
    assert isinstance(duration, float) and 11.0 <= duration <= 20.0


async def test_a_finished_stage_without_a_reported_duration_spans_start_to_end(env: Env) -> None:
    await insert_task("t1", kind="lifecycle", status="running")
    async with write_tx() as db:
        await _upsert(
            db, "t1", 1, _step("completed", agent_id=None, label="merge"), None, [], (None, None),
            measured=(100.0, 103.5),
        )  # fmt: skip
    assert (await _row("t1", "merge"))["duration_s"] == 3.5
