"""A running lifecycle stage's numbers come from its live transcript until the progress entry
has them (it has them only once the stage ends)."""

import json
from pathlib import Path
from typing import Any

from src.engine_lifecycle import _fill, _live_numbers
from src.stages import StageNumbers

AGENT = "agent-1"


def _assistant(msg_id: str, ts: str, blocks: list[dict[str, Any]], context: int) -> str:
    usage = {"input_tokens": 3, "cache_read_input_tokens": context - 3, "output_tokens": 50}
    record = {
        "type": "assistant", "agentId": AGENT, "timestamp": ts,
        "message": {"id": msg_id, "model": "m", "usage": usage, "content": blocks},
    }  # fmt: skip
    return json.dumps(record) + "\n"


def _result(use_id: str, ts: str) -> str:
    content = [{"type": "tool_result", "tool_use_id": use_id, "content": "ok"}]
    record = {"type": "user", "agentId": AGENT, "timestamp": ts, "message": {"content": content}}
    return json.dumps(record) + "\n"


def _use(use_id: str, name: str) -> dict[str, Any]:
    return {"type": "tool_use", "id": use_id, "name": name, "input": {}}


def test_live_numbers_of_a_running_stage(tmp_path: Path) -> None:
    path = tmp_path / "agent.jsonl"
    path.write_text(
        _assistant("m1", "2026-01-01T10:00:00Z", [_use("u1", "Read")], 1000)
        + _result("u1", "2026-01-01T10:00:05Z")
        + _assistant("m2", "2026-01-01T10:01:00Z", [_use("u2", "Bash")], 4000)
    )
    times = (1000.0, 1090.0)
    live = _live_numbers(path, AGENT, times, now=1100.0)
    assert live == StageNumbers(
        agent_type=None, model=None, stage_tokens=4000, tool_calls=2, last_tool="Bash",
        duration_s=100.0, last_progress_at=1090.0,  # to now: a silent command keeps counting
    )  # fmt: skip
    # a final StructuredOutput call is not the work's last tool
    with path.open("a") as fh:
        fh.write(_assistant("m3", "2026-01-01T10:02:00Z", [_use("u3", "StructuredOutput")], 4100))
    again = _live_numbers(path, AGENT, times)
    assert again is not None and (again.last_tool, again.tool_calls) == ("Bash", 3)
    assert _live_numbers(path, "another-agent", times) is None
    assert _live_numbers(tmp_path / "missing.jsonl", AGENT, times) is None


def test_live_numbers_read_only_appended_lines(tmp_path: Path) -> None:
    """Each reading parses only complete lines added since the last one; a partial line waits;
    a truncated (replaced) transcript is read again from the start."""
    path = tmp_path / "agent.jsonl"
    path.write_text(_assistant("m1", "t", [_use("u1", "Read")], 10))
    first = _live_numbers(path, AGENT, (None, None))
    assert first is not None and (first.tool_calls, first.last_tool) == (1, "Read")
    line = _assistant("m2", "t", [_use("u2", "Edit")], 20)
    with path.open("a") as fh:
        fh.write(line[:30])  # partial
    partial = _live_numbers(path, AGENT, (None, None))
    assert partial is not None and partial.tool_calls == 1
    with path.open("a") as fh:
        fh.write(line[30:] + _assistant("m2", "t", [_use("u2", "Edit")], 20))  # repeated turn
    grown = _live_numbers(path, AGENT, (None, None))
    assert grown is not None
    assert (grown.tool_calls, grown.last_tool, grown.stage_tokens) == (2, "Edit", 20)
    path.write_text(_assistant("m9", "t", [_use("u9", "Grep")], 5))  # replaced, shorter
    again = _live_numbers(path, AGENT, (None, None))
    assert again is not None and (again.tool_calls, again.last_tool) == (1, "Grep")


def test_live_numbers_skip_garbage_and_synthetic_turns(tmp_path: Path) -> None:
    path = tmp_path / "agent.jsonl"
    synthetic = json.loads(_assistant("m3", "t", [], 0))
    synthetic["message"]["usage"] = {"input_tokens": 0, "output_tokens": 0}
    path.write_bytes(
        b'["assistant"]\r\n' + b"not json assistant\n"
        + _assistant("m1", "t", [_use("u1", "Bash")], 300).encode()
        + (json.dumps(synthetic) + "\r\n").encode()
    )  # fmt: skip
    live = _live_numbers(path, AGENT, (None, None))
    assert live is not None and (live.tool_calls, live.stage_tokens) == (1, 300)


def test_fill_keeps_progress_numbers_and_fills_the_gaps() -> None:
    progress = StageNumbers("dx-a", "m", None, 7, None, None, None)
    live = StageNumbers(None, None, 500, 9, "Bash", 12.0, 99.0)
    assert _fill(progress, live) == StageNumbers("dx-a", "m", 500, 7, "Bash", 12.0, 99.0)
