import json
import shutil
import subprocess
import threading
from pathlib import Path

import pytest

from src import runlocator
from src.auth import Access
from src.database import write_tx
from src.journal import ToolCall
from src.reports.content import _evidence
from tests.helpers import Env
from tests.reports_fixture import client_as, insert_attempt, insert_event, insert_step, insert_task
from tests.test_debug import SK

pytestmark = pytest.mark.usefixtures("reports")

SCRIPT = "export const meta = { name: 'w' }\nphase('One')"
STAGE_PROMPT = f"Implement it. token {SK}"


def jsonl(path: Path, records: list[dict[str, object]]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text("".join(json.dumps(r) + "\n" for r in records))


async def plant_lifecycle(env: Env) -> Path:
    await insert_task(
        "w1", kind="lifecycle", agent="lead", status="completed", session_id="s1",
        run_id="wf_1", description=f"Build it {SK}", input_context=json.dumps({"k": 1}),
        args_json=json.dumps({"plan_pinned": False}),
    )  # fmt: skip
    await insert_attempt("w1", 1, ended_at=1.0)
    await insert_step("w1", "implement@a1", phase="Implement", status="completed")
    store = env.engine.runstore
    run_dir = store.task_dir("w1")
    jsonl(store.attempt_paths("w1", 1)[0], [
        {"type": "system", "subtype": "init"},
        {"type": "system", "subtype": "task_started", "prompt": SCRIPT},
    ])  # fmt: skip
    store.attempt_agents_path("w1", 1).write_text(json.dumps({"dx-impl": {"prompt": "be good"}}))
    (run_dir / "run.json").write_text(json.dumps({"workflowProgress": [
        {"type": "workflow_agent", "label": "implement@a1", "promptPreview": "Implement…",
         "resultPreview": "done…"},
    ]}))  # fmt: skip
    jsonl(run_dir / "journal.jsonl", [
        {"type": "started", "key": "k1", "label": "implement@a1", "agentId": "a1",
         "phase": "Implement"},
        {"type": "result", "key": "k1", "agentId": "a1", "result": {"ok": True, "secret": SK}},
    ])  # fmt: skip
    jsonl(store.step_copy_path("w1", "implement@a1"), [
        {"type": "user", "message": {"role": "user", "content": STAGE_PROMPT},
         "timestamp": "2026-01-02T19:40:01Z"},
        {"type": "assistant", "message": {"content": [{"type": "text", "text": "ok"}]},
         "timestamp": "2026-01-02T19:40:05Z"},
    ])  # fmt: skip
    return run_dir


CONTENT_PATHS = [
    "/api/v1/agents/implementer/prompt", "/api/v1/tasks/w1/prompts", "/api/v1/tasks/w1/events",
    "/api/v1/tasks/w1/stages/implement@a1/result",
    "/api/v1/tasks/w1/stages/implement@a1/transcript",
]  # fmt: skip


async def test_task_prompts(reports: Env) -> None:
    await plant_lifecycle(reports)
    async with client_as(reports, Access.content) as client:
        body = (await client.get("/api/v1/tasks/w1/prompts")).json()
    assert body["workflow_script"] == SCRIPT
    assert body["input_context"] == {"k": 1} and body["args"] == {"plan_pinned": False}
    assert body["agents"] == [{"n": 1, "definitions": {"dx-impl": {"prompt": "be good"}}}]
    (stage,) = body["stages"]
    assert (stage["label"], stage["prompt_preview"]) == ("implement@a1", "Implement…")
    assert stage["prompt"].startswith("Implement it. token ") and SK not in stage["prompt"]
    assert SK not in body["description"]


async def test_prompts_of_pruned_task(reports: Env) -> None:
    run_dir = await plant_lifecycle(reports)
    shutil.rmtree(run_dir)
    async with client_as(reports, Access.content) as client:
        response = await client.get("/api/v1/tasks/w1/prompts")
    body = response.json()
    pruned = {"available": False, "reason": "pruned"}
    assert response.status_code == 200 and body["description"].startswith("Build it")
    assert body["workflow_script"] == pruned
    assert body["agents"] == [{"n": 1, "definitions": pruned}]


async def test_single_task_prompts(reports: Env) -> None:
    await insert_task("s1", description="Say done")
    async with client_as(reports, Access.content) as client:
        body = (await client.get("/api/v1/tasks/s1/prompts")).json()
        result = await client.get("/api/v1/tasks/s1/stages/plan/result")
    assert (body["workflow_script"], body["stages"], body["agents"]) == (None, [], [])
    assert result.status_code == 404


async def test_stage_result_and_transcript(reports: Env) -> None:
    await plant_lifecycle(reports)
    async with client_as(reports, Access.content) as client:
        result = (await client.get("/api/v1/tasks/w1/stages/implement@a1/result")).json()
        transcript = (
            await client.get("/api/v1/tasks/w1/stages/implement@a1/transcript?limit=1")
        ).json()
    assert result["result_preview"] == "done…" and result["result"]["ok"] is True
    assert result["paths_unreviewed"] is None  # not a review stage
    assert result["claims_unverified"] is None  # not a review or QA stage
    assert SK not in json.dumps(result)
    assert len(transcript["entries"]) == 1 and transcript["next_cursor"]
    assert SK not in json.dumps(transcript)


@pytest.mark.parametrize("label", ["..%2Fx", "nope", "implement"])
async def test_stage_label_is_matched_not_joined(reports: Env, label: str) -> None:
    await plant_lifecycle(reports)
    async with client_as(reports, Access.content) as client:
        for leaf in ("result", "transcript"):
            response = await client.get(f"/api/v1/tasks/w1/stages/{label}/{leaf}")
            assert response.status_code == 404, (label, leaf)


async def test_task_events_full_data(reports: Env) -> None:
    await plant_lifecycle(reports)
    await insert_event("w1", "permission_denied", {"tool": "Bash", "message": f"no {SK}"}, 5.0)
    async with client_as(reports, Access.content) as client:
        rows = (await client.get("/api/v1/tasks/w1/events")).json()["rows"]
        missing = await client.get("/api/v1/tasks/nope/events")
    (row,) = rows
    assert row["data"]["tool"] == "Bash" and row["data"]["message"].startswith("no ")
    assert SK not in row["data"]["message"]
    assert missing.status_code == 404


async def test_agent_prompt(reports: Env) -> None:
    async with client_as(reports, Access.content) as client:
        body = (await client.get("/api/v1/agents/implementer/prompt")).json()
        alias = await client.get("/api/v1/agents/dev/prompt")
        missing = await client.get("/api/v1/agents/nobody/prompt")
    assert body["id"] == "implementer" and isinstance(body["system_prompt"], str)
    assert set(body) == {"id", "model", "effort", "tools", "disallowed_tools", "system_prompt"}
    assert alias.json()["id"] == "implementer" and missing.status_code == 404


async def test_content_redacted_everywhere(reports: Env) -> None:
    await plant_lifecycle(reports)
    await insert_event("w1", "spawn_failed", {"error": SK}, 6.0)
    async with client_as(reports, Access.content) as client:
        for path in CONTENT_PATHS:
            response = await client.get(path)
            assert response.status_code == 200, path
            assert SK not in response.text, path


PRUNED = {"available": False, "reason": "pruned"}


async def test_transcript_of_pruned_task_is_the_marker(reports: Env) -> None:
    run_dir = await plant_lifecycle(reports)
    shutil.rmtree(run_dir)
    async with client_as(reports, Access.content) as client:
        response = await client.get("/api/v1/tasks/w1/stages/implement@a1/transcript")
    assert response.status_code == 200, response.text
    body = response.json()
    assert (body["entries"], body["next_cursor"], body["transcript"]) == ([], None, PRUNED)


async def test_transcript_of_stage_not_yet_journaled(reports: Env) -> None:
    await plant_lifecycle(reports)
    await insert_step("w1", "qa@a1", phase="QA", status="running")
    async with client_as(reports, Access.content) as client:
        response = await client.get("/api/v1/tasks/w1/stages/qa@a1/transcript")
    assert response.status_code == 200, response.text
    assert (response.json()["entries"], response.json()["transcript"]) == ([], None)


async def test_prompts_of_pruned_task_keep_the_stages(reports: Env) -> None:
    run_dir = await plant_lifecycle(reports)
    shutil.rmtree(run_dir)
    async with client_as(reports, Access.content) as client:
        body = (await client.get("/api/v1/tasks/w1/prompts")).json()
    assert body["stages"] == [{"label": "implement@a1", "prompt_preview": PRUNED, "prompt": PRUNED}]


async def test_missing_file_of_a_live_task_is_not_pruned(reports: Env) -> None:
    await plant_lifecycle(reports)
    reports.engine.runstore.attempt_agents_path("w1", 1).unlink()
    reports.engine.runstore.step_copy_path("w1", "implement@a1").unlink()
    async with client_as(reports, Access.content) as client:
        body = (await client.get("/api/v1/tasks/w1/prompts")).json()
    assert body["agents"] == [{"n": 1, "definitions": None}]
    assert body["stages"][0]["prompt"] is None


async def test_transcript_route_parses_streams_off_the_loop(
    reports: Env, monkeypatch: pytest.MonkeyPatch
) -> None:
    await plant_lifecycle(reports)
    loop_thread = threading.get_ident()
    seen: list[bool] = []
    real = runlocator.stream_events

    def spy(path: Path) -> list[object]:
        seen.append(threading.get_ident() == loop_thread)
        return real(path)

    monkeypatch.setattr(runlocator, "stream_events", spy)
    async with client_as(reports, Access.content) as client:
        await client.get("/api/v1/tasks/w1/stages/implement@a1/transcript")
        await client.get("/api/v1/tasks/w1/prompts")
    assert seen and not any(seen)


FIXTURE_WORKTREE = "/srv/dioxide/worktrees/t-1"
REVIEW = "review-r1-rev-a"
REVIEW_TRANSCRIPT = Path(__file__).parent / "fixtures" / "review_stage_transcript.jsonl"
COVERAGE = [
    {"path": "docs/openapi.json", "status": "skipped", "reason": "generated"},
    {"path": "src/app.py", "status": "reviewed", "reason": ""},
    {"path": "tests/test_app.py", "status": "reviewed", "reason": ""},
]
READ_TEST = {"type": "assistant", "agentId": "a0c1review", "message": {"id": "msg_07", "content": [
    {"type": "tool_use", "id": "toolu_07read", "name": "Read",
     "input": {"file_path": f"{FIXTURE_WORKTREE}/tests/../tests/test_app.py"}},
]}}  # fmt: skip


def _git(repo: Path, *args: str) -> None:
    subprocess.run(["git", "-C", str(repo), *args], capture_output=True, check=True)


def _branch_repo(repo: Path) -> None:
    """main: src/app.py and a generated docs/openapi.json; the feature branch changes both and
    adds a test file."""
    repo.mkdir()
    _git(repo, "init", "-q", "-b", "main")
    _git(repo, "config", "user.email", "t@example.invalid")
    _git(repo, "config", "user.name", "t")
    (repo / "src").mkdir()
    (repo / "src" / "app.py").write_text("def run():\n    return 1\n")
    (repo / "docs").mkdir()
    (repo / "docs" / "openapi.json").write_text("{}\n")
    _git(repo, "add", ".")
    _git(repo, "commit", "-qm", "base")
    _git(repo, "checkout", "-qb", "dioxide/feature-t1")
    (repo / "src" / "app.py").write_text("def run():\n    return 2\n")
    (repo / "tests").mkdir()
    (repo / "tests" / "test_app.py").write_text("def test_run(): ...\n")
    (repo / "docs" / "openapi.json").write_text('{"paths": {}}\n')
    _git(repo, "add", "-A")
    _git(repo, "commit", "-qm", "feature")


async def plant_review(
    env: Env,
    tmp_path: Path,
    result: dict[str, object],
    extra: list[str] | None = None,
    label: str = REVIEW,
    phase: str = "Review",
) -> Path:
    """A completed lifecycle task whose review stage ran on a real worktree; the stage
    transcript is the fixture with its worktree path pointed at that repo."""
    repo = tmp_path / "worktree"
    _branch_repo(repo)
    await insert_task(
        "r1", kind="lifecycle", agent="lead", status="completed", session_id="s1",
        run_id="wf_1", base_branch="main", branch="dioxide/feature-t1", worktree=str(repo),
    )  # fmt: skip
    await insert_attempt("r1", 1, ended_at=1.0)
    await insert_step("r1", label, phase=phase, status="completed", agent_id="a0c1review")
    store = env.engine.runstore
    jsonl(store.task_dir("r1") / "journal.jsonl", [
        {"type": "started", "key": "k1", "label": label, "agentId": "a0c1review",
         "phase": phase},
        {"type": "result", "key": "k1", "agentId": "a0c1review", "result": result},
    ])  # fmt: skip
    text = REVIEW_TRANSCRIPT.read_text(encoding="utf-8") + "".join(e + "\n" for e in extra or [])
    copy = store.step_copy_path("r1", label)
    copy.parent.mkdir(parents=True, exist_ok=True)
    copy.write_text(text.replace(FIXTURE_WORKTREE, str(repo)), encoding="utf-8")
    return repo


async def _unreviewed(env: Env) -> object:
    async with client_as(env, Access.content) as client:
        response = await client.get(f"/api/v1/tasks/r1/stages/{REVIEW}/result")
    assert response.status_code == 200, response.text
    return response.json()["paths_unreviewed"]


def _review(coverage: object) -> dict[str, object]:
    return {"verdict": "approve", "findings": [], "coverage": coverage}


async def test_review_that_skipped_the_added_test_lists_it(reports: Env, tmp_path: Path) -> None:
    # The fixture review saw tests/test_app.py only in --stat output, then narrowed the diff.
    await plant_review(reports, tmp_path, _review(COVERAGE))
    assert await _unreviewed(reports) == ["tests/test_app.py"]


async def test_full_review_has_nothing_unreviewed(reports: Env, tmp_path: Path) -> None:
    await plant_review(reports, tmp_path, _review(COVERAGE), [json.dumps(READ_TEST)])
    assert await _unreviewed(reports) == []


@pytest.mark.parametrize(
    ("coverage", "unreviewed"),
    [
        (COVERAGE[1:], ["docs/openapi.json"]),  # no entry
        ([{**COVERAGE[0], "reason": ""}, *COVERAGE[1:]], ["docs/openapi.json"]),  # no reason
        # A file the branch added is reviewed as code: skipping it never covers it.
        (
            [*COVERAGE[:2], {**COVERAGE[2], "status": "skipped", "reason": "fake"}],
            ["tests/test_app.py"],
        ),
    ],
)
async def test_coverage_entries_are_checked(
    reports: Env, tmp_path: Path, coverage: list[dict[str, str]], unreviewed: list[str]
) -> None:
    await plant_review(reports, tmp_path, _review(coverage), [json.dumps(READ_TEST)])
    assert await _unreviewed(reports) == unreviewed


async def test_unreviewed_paths_use_the_recorded_head(reports: Env, tmp_path: Path) -> None:
    repo = await plant_review(reports, tmp_path, _review(COVERAGE))
    base = subprocess.run(
        ["git", "-C", str(repo), "rev-parse", "main"], capture_output=True, text=True, check=True
    ).stdout.strip()
    async with write_tx() as db:  # the review saw the branch before the feature commit
        await db.execute("UPDATE steps SET git_head = ? WHERE task_id = 'r1'", (base,))
    assert await _unreviewed(reports) == []


async def test_unreviewed_paths_not_knowable_are_null(reports: Env, tmp_path: Path) -> None:
    await plant_review(reports, tmp_path, {"verdict": "approve", "findings": []})
    assert await _unreviewed(reports) is None  # a result without coverage


async def test_unreviewed_paths_without_worktree_are_null(reports: Env, tmp_path: Path) -> None:
    repo = await plant_review(reports, tmp_path, _review(COVERAGE))
    shutil.rmtree(repo)
    assert await _unreviewed(reports) is None


async def test_unreviewed_paths_of_pruned_transcript_are_null(reports: Env, tmp_path: Path) -> None:
    await plant_review(reports, tmp_path, _review(COVERAGE))
    reports.engine.runstore.step_copy_path("r1", REVIEW).unlink()
    assert await _unreviewed(reports) is None


def _result(name: str, text: str, **args: str) -> ToolCall:
    return ToolCall("t", name, args, text, None)


def test_diff_header_in_any_tool_result_is_evidence() -> None:
    # A large Bash diff is persisted to a tool-results file; the reviewer Reads that file.
    persisted = _result(
        "Read", "1\tdiff --git a/x.py b/x.py\n2\tindex 1111111..2222222 100644\n"
        "3\t--- a/x.py\n4\t+++ b/x.py\n5\t@@ -1 +1 @@\n",
        file_path="/srv/session/tool-results/b1.txt",
    )  # fmt: skip
    assert _evidence([persisted], FIXTURE_WORKTREE) == {"x.py"}
    assert _evidence([_result("Grep", "+++ b/y.py")], FIXTURE_WORKTREE) == {"y.py"}


def test_quoted_diff_header_is_unquoted() -> None:
    text = '+++ "b/docs/a b\\303\\251.md"\n+++ "b/q\\"t\\\\\\tx.py"\n'
    assert _evidence([_result("Bash", text)], FIXTURE_WORKTREE) == {
        "docs/a b\u00e9.md", 'q"t\\\tx.py',
    }  # fmt: skip


def _bash(
    use_id: str, command: str, output: str | None = "ok", is_error: bool = False
) -> list[str]:
    """A Bash tool_use record, and its tool_result unless ``output`` is None."""
    block = {"type": "tool_use", "id": use_id, "name": "Bash", "input": {"command": command}}
    use = {"type": "assistant", "agentId": "a0c1review",
           "message": {"id": f"m_{use_id}", "content": [block]}}  # fmt: skip
    records = [use]
    if output is not None:
        records.append({"type": "user", "agentId": "a0c1review", "message": {"content": [
            {"type": "tool_result", "tool_use_id": use_id, "content": output,
             "is_error": is_error},
        ]}})  # fmt: skip
    return [json.dumps(r) for r in records]


def _deleted_diff_use(use_id: str, output: str) -> list[str]:
    return _bash(use_id, "git diff main...dioxide/feature-t1 -- docs", output)


DELETED_DIFF = (
    "diff --git a/docs/openapi.json b/docs/openapi.json\ndeleted file mode 100644\n"
    "--- a/docs/openapi.json\n+++ /dev/null\n@@ -1 +0,0 @@\n-{}\n"
)


@pytest.mark.parametrize(
    ("extra", "unreviewed"),
    [
        ([], ["docs/openapi.json"]),  # a deleted file seen nowhere
        (_deleted_diff_use("d1", DELETED_DIFF), []),  # its `--- a/` header is the evidence
        (
            _deleted_diff_use(
                "d2", DELETED_DIFF.replace("a/docs", '"a/docs').replace("json\n+++", 'json"\n+++')
            ),
            [],
        ),  # quoted header
    ],
)
async def test_deleted_path_is_evidenced_by_its_old_side_header(
    reports: Env, tmp_path: Path, extra: list[str], unreviewed: list[str]
) -> None:
    repo = await plant_review(
        reports, tmp_path, _review([{**COVERAGE[0], "status": "reviewed"}, *COVERAGE[1:]]),
        [json.dumps(READ_TEST), *extra],
    )  # fmt: skip
    _git(repo, "rm", "-q", "docs/openapi.json")
    _git(repo, "commit", "-qm", "drop generated file")
    assert await _unreviewed(reports) == unreviewed


def test_old_side_header_is_evidence_only_for_deleted_paths() -> None:
    text = "--- a/x.py\n+++ b/x.py\n--- a/gone.py\n+++ /dev/null\n--- a/z.py\n"
    calls = [_result("Bash", text)]
    assert _evidence(calls, FIXTURE_WORKTREE) == {"x.py"}
    assert _evidence(calls, FIXTURE_WORKTREE, {"gone.py"}) == {"x.py", "gone.py"}


NO_CHECKS: dict[str, object] = {"verdict": "approve", "findings": [], "coverage": COVERAGE}
UNIT = [*_bash("u1", "ruff check ."), *_bash("u2", "run-tests tests/unit -q", "12 passed")]
CLAIM = {"command": "run-tests tests/integrations/test_activity.py", "result": "pass",
         "source": "executed"}  # fmt: skip


async def _claims(env: Env, label: str = REVIEW) -> object:
    async with client_as(env, Access.content) as client:
        response = await client.get(f"/api/v1/tasks/r1/stages/{label}/result")
    assert response.status_code == 200, response.text
    assert "claims_unverified" in response.json()
    return response.json()["claims_unverified"]


async def _checked(
    env: Env, tmp_path: Path, checks: object, extra: list[str], label: str = REVIEW
) -> object:
    phase = "QA" if label.startswith("qa") else "Review"
    result = {**NO_CHECKS, "checks": checks}
    await plant_review(env, tmp_path, result, extra, label, phase)
    return await _claims(env, label)


async def test_claim_without_a_matching_command_is_listed(reports: Env, tmp_path: Path) -> None:
    # The 806 shape: an integration test result claimed, only unit commands ran.
    found = await _checked(reports, tmp_path, [CLAIM], UNIT)
    assert found == [
        {"command": CLAIM["command"], "source": "executed", "reason": "no_matching_command"}
    ]


@pytest.mark.parametrize("source", ["not_verified", "reused"])
async def test_reused_and_not_verified_claims_are_never_flagged(
    reports: Env, tmp_path: Path, source: str
) -> None:
    claim = CLAIM | {"source": source, "evidence_path": "/x/verify.log"}
    assert await _checked(reports, tmp_path, [claim], UNIT) == []


async def test_cached_claim_is_checked_like_executed(reports: Env, tmp_path: Path) -> None:
    found = await _checked(reports, tmp_path, [CLAIM | {"source": "cached"}], UNIT)
    assert found == [
        {"command": CLAIM["command"], "source": "cached", "reason": "no_matching_command"}
    ]


async def test_whitespace_and_env_prefix_still_match(reports: Env, tmp_path: Path) -> None:
    ran = _bash("b1", "CI=1   run-tests  -q\n  tests/unit", "3 passed")
    claim = {"command": " run-tests -q\ttests/unit ", "result": "pass", "source": "executed"}
    assert await _checked(reports, tmp_path, [claim], ran) == []


async def test_command_without_a_result_is_no_result(reports: Env, tmp_path: Path) -> None:
    ran = _bash("b1", "run-tests tests/unit -q", output=None)
    claim = {"command": "run-tests tests/unit -q", "result": "pass", "source": "executed"}
    found = await _checked(reports, tmp_path, [claim], ran)
    assert found == [{"command": claim["command"], "source": "executed", "reason": "no_result"}]


async def test_a_finished_run_backs_a_claim_despite_an_unfinished_one(
    reports: Env, tmp_path: Path
) -> None:
    ran = [*_bash("b1", "run-tests tests/unit -q", output=None), *UNIT[2:]]
    claim = {"command": "run-tests tests/unit -q", "result": "pass", "source": "executed"}
    assert await _checked(reports, tmp_path, [claim], ran) == []


async def test_failed_command_still_backs_the_claim(reports: Env, tmp_path: Path) -> None:
    ran = _bash("b1", "run-tests tests/unit -q", "1 failed", is_error=True)
    claim = {"command": "run-tests tests/unit -q", "result": "fail", "source": "executed"}
    assert await _checked(reports, tmp_path, [claim], ran) == []  # result mismatch is not judged


async def test_empty_checks_list_has_nothing_unverified(reports: Env, tmp_path: Path) -> None:
    assert await _checked(reports, tmp_path, [], UNIT) == []


async def test_blank_command_never_matches(reports: Env, tmp_path: Path) -> None:
    blank = {"command": "  ", "result": "pass", "source": "executed"}
    found = await _checked(reports, tmp_path, [blank], UNIT)
    assert found == [{"command": "  ", "source": "executed", "reason": "no_matching_command"}]


ZERO = {"command": "run-tests tests/unit -q", "result": "pass", "source": "executed",
        "tests_executed": 0}  # fmt: skip


async def test_pass_with_zero_tests_executed_is_listed(reports: Env, tmp_path: Path) -> None:
    found = await _checked(reports, tmp_path, [ZERO], UNIT)
    assert found == [{"command": ZERO["command"], "source": "executed", "reason": "zero_tests"}]


async def test_zero_tests_is_listed_for_a_cached_claim(reports: Env, tmp_path: Path) -> None:
    found = await _checked(reports, tmp_path, [ZERO | {"source": "cached"}], UNIT)
    assert [f["reason"] for f in found] == ["zero_tests"]  # type: ignore[index]


@pytest.mark.parametrize(
    "entry",
    [
        pytest.param({"tests_executed": 12}, id="positive_count"),
        pytest.param({"tests_executed": None}, id="count_absent"),
        pytest.param({"result": "fail"}, id="fail_with_zero"),
        pytest.param({"source": "reused", "evidence_path": "/x/verify.log"}, id="reused"),
        pytest.param({"source": "not_verified"}, id="not_verified"),
        pytest.param({"result": "not_run", "source": "not_verified"}, id="not_run"),
        pytest.param({"tests_executed": False}, id="bool_is_not_a_count"),
    ],
)
async def test_zero_tests_rule_leaves_other_entries_alone(
    reports: Env, tmp_path: Path, entry: dict[str, object]
) -> None:
    claim = {k: v for k, v in (ZERO | entry).items() if v is not None}
    assert await _checked(reports, tmp_path, [claim], UNIT) == []


async def test_unbacked_zero_tests_entry_is_listed_once_with_the_first_reason(
    reports: Env, tmp_path: Path
) -> None:
    claim = ZERO | {"command": "run-tests tests/other -q"}
    found = await _checked(reports, tmp_path, [claim], UNIT)
    assert found == [
        {"command": claim["command"], "source": "executed", "reason": "no_matching_command"}
    ]


async def test_qa_stage_claims_are_checked(reports: Env, tmp_path: Path) -> None:
    found = await _checked(reports, tmp_path, [CLAIM], UNIT, label="qa-r1")
    assert [f["reason"] for f in found] == ["no_matching_command"]  # type: ignore[index]


@pytest.mark.parametrize(
    "case", ["no_checks", "malformed", "pruned", "implement", "verify-r1", "verify-qa-r1@a1"]
)
async def test_claims_not_knowable_are_null(reports: Env, tmp_path: Path, case: str) -> None:
    result = {**NO_CHECKS, "checks": [CLAIM]}
    label, phase = (REVIEW, "Review")
    if case == "no_checks":
        result = NO_CHECKS
    elif case == "malformed":
        result = {**NO_CHECKS, "checks": "none"}
    elif case == "implement":
        label, phase = ("implement", "Implement")  # not a review or QA stage
    elif case.startswith("verify-"):  # the verify script stages run in the Review / QA phases
        label, phase = (case, "QA" if "-qa-" in case else "Review")
    await plant_review(reports, tmp_path, result, UNIT, label, phase)
    if case == "pruned":
        reports.engine.runstore.step_copy_path("r1", REVIEW).unlink()
    assert await _claims(reports, label) is None


async def test_claims_leak_nothing_but_the_claimed_command(reports: Env, tmp_path: Path) -> None:
    ran = _bash("b1", "deploy --token SECRET-TRANSCRIPT-TEXT", "SECRET-OUTPUT")
    await plant_review(reports, tmp_path, {**NO_CHECKS, "checks": [CLAIM]}, ran)
    async with client_as(reports, Access.content) as client:
        response = await client.get(f"/api/v1/tasks/r1/stages/{REVIEW}/result")
    assert "SECRET" not in response.text
    assert response.json()["claims_unverified"][0]["command"] == CLAIM["command"]


async def test_stage_result_preview_of_a_restarted_label_is_its_own_runs(reports: Env) -> None:
    """A label that ran twice has a progress entry per agent: the preview is the latest run's
    (the step's own agent), not the first entry's."""
    run_dir = await plant_lifecycle(reports)
    (run_dir / "run.json").write_text(json.dumps({"workflowProgress": [
        {"type": "workflow_agent", "label": "implement@a1", "agentId": "a1",
         "resultPreview": "first run…"},
        {"type": "workflow_agent", "label": "implement@a1", "agentId": "a2",
         "resultPreview": "second run…"},
    ]}))  # fmt: skip
    jsonl(run_dir / "journal.jsonl", [
        {"type": "started", "key": "k1", "label": "implement@a1", "agentId": "a1",
         "phase": "Implement"},
        {"type": "started", "key": "k1", "label": "implement@a1", "agentId": "a2",
         "phase": "Implement"},
        {"type": "result", "key": "k1", "agentId": "a2", "result": {"ok": True}},
    ])  # fmt: skip
    async with client_as(reports, Access.content) as client:
        result = (await client.get("/api/v1/tasks/w1/stages/implement@a1/result")).json()
    assert result["result_preview"] == "second run…"
