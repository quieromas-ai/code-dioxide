"""Contract between the engine and feature-lifecycle.js: every ask the script can return goes
through the engine's ``apply_return`` and ``answer()``, and the answers the engine appends are
consumed by the script on the resumed run."""

import json
import shutil
from typing import Any

import pytest

from src import engine_lifecycle
from src.database import write_tx
from tests.helpers import Env, submit, task_row
from tests.workflow.run import run_workflow
from tests.workflow.test_feature_lifecycle import (
    APPROVE,
    BLOCKED,
    CHANGES,
    DEPLOYED,
    GREEN,
    IMPL,
    MERGED,
    PLAN,
    SCRIPT,
    _args,
    _declared,
    _responses,
    _verified,
    _vresponses,
    _with_epoch,
)

pytestmark = [
    pytest.mark.skipif(
        shutil.which("node") is None, reason="node is required for the workflow harness tests"
    ),
    pytest.mark.usefixtures("spawned"),
]

GO = {"action": "continue", "extra_rounds": 0, "guidance": ""}
ASKS = {"needs_human": {"question": "Which storage backend?"}}
ONE_ROUND = {"review_rounds": 1, "qa_rounds": 3}

# kind -> (script args, first-run responses, extra responses for the answered run)
CASES: dict[str, tuple[dict[str, Any], dict[str, list[Any]], dict[str, list[Any]]]] = {
    "plan_approval": (
        _args(plan_gate=True),
        _responses(),
        _with_epoch(_responses(), 1, skip=("plan",)) | {"interpret-plan-1": [GO]},
    ),
    "rounds_exhausted": (
        _args(limits=ONE_ROUND),
        _responses(**{"review-r1-rev-a": [CHANGES]}),
        {
            "interpret-review-r1-1": [GO],
            "review-r1-rev-a@a1": [APPROVE],
            "qa-r1@a1": [GREEN],
            "deploy@a1": [DEPLOYED],
            "merge@a1": [MERGED],
        },
    ),
    "merge_blocked": (
        _args(),
        _responses(merge=[BLOCKED]),
        {"interpret-merge-1": [GO], "qa-r1@a1": [GREEN], "merge@a1": [MERGED]},
    ),
    "question": (
        _args(),
        _responses(implement=[IMPL | ASKS]),
        _with_epoch(_responses(), 1, skip=("plan", "setup")),
    ),
}


async def engine_answers(env: Env, workflow_return: dict[str, Any]) -> list[dict[str, Any]]:
    """The answers list the engine builds from this return: apply_return, then answer()."""
    task_id = str((await submit(env, "Build it", agent="team-leader"))["task_id"])
    update: dict[str, Any] = {"status": "needs_human", "error": None}
    assert engine_lifecycle.apply_return(env.engine, update, workflow_return, None) is False
    assert update["status"] == "needs_human", update
    async with write_tx() as db:
        await db.execute(
            "UPDATE tasks SET status = 'needs_human', question_json = ?, output_json = ? "
            "WHERE id = ?",
            (update["question_json"], update["output_json"], task_id),
        )
    answered = await env.engine.answer(task_id, "go on", "mcp")
    assert answered["status"] == "queued", answered
    answers = (await task_row(task_id)).args_dict["answers"]
    assert isinstance(answers, list)
    return answers


# A declared project (verify stages): a red verify exhausting the review budget, and a reviewer
# question after a green verify (the verify step replays, it is not run again).
VERIFIED_AFTER = {
    "verify-qa-r1@a1": [_verified(name="verify-qa-r1")], "qa-r1@a1": [GREEN],
    "deploy@a1": [DEPLOYED], "merge@a1": [MERGED],
}  # fmt: skip
DECLARED_CASES: dict[str, tuple[str, dict[str, Any], dict[str, list[Any]], dict[str, Any]]] = {
    "red_verify": (
        "rounds_exhausted",
        _declared(limits=ONE_ROUND),
        _vresponses(**{"verify-r1": [_verified(1)]}),
        VERIFIED_AFTER | {
            "interpret-review-r1-1": [GO], "verify-r1@a1": [_verified()],
            "review-r1-rev-a@a1": [APPROVE],
        },
    ),
    "reviewer_question": (
        "question",
        _declared(),
        _vresponses(**{"review-r1-rev-a": [APPROVE | ASKS]}),
        VERIFIED_AFTER | {"review-r1-rev-a@a1": [APPROVE]},
    ),
}  # fmt: skip


@pytest.mark.parametrize("kind", list(CASES))
async def test_engine_answer_consumed_by_script(env: Env, kind: str) -> None:
    args, responses, after = CASES[kind]
    await _answer_round_trip(env, kind, args, responses, after)


@pytest.mark.parametrize("case", list(DECLARED_CASES))
async def test_engine_answer_consumed_by_script_with_verify(env: Env, case: str) -> None:
    kind, args, responses, after = DECLARED_CASES[case]
    await _answer_round_trip(env, kind, args, responses, after)


# An amend answer at each gate re-plans with the previous plan, on plan_amend_model when set; the
# engine's answer is consumed all the same.
AMEND = {"action": "amend", "extra_rounds": 0, "guidance": "split the second step"}
AMEND_CASES: dict[str, tuple[dict[str, Any], dict[str, list[Any]], str]] = {
    "plan_approval": (
        _args(plan_gate=True),
        _responses(),
        "interpret-plan-1",
    ),
    "rounds_exhausted": (
        _args(limits=ONE_ROUND),
        _responses(**{"review-r1-rev-a": [CHANGES]}),
        "interpret-review-r1-1",
    ),
    "merge_blocked": (_args(), _responses(merge=[BLOCKED]), "interpret-merge-1"),
}


@pytest.mark.parametrize("kind", list(AMEND_CASES))
async def test_engine_amend_answer_replans_on_plan_amend_model(env: Env, kind: str) -> None:
    args, responses, interpret = AMEND_CASES[kind]
    args = args | {"plan_amend_model": "cheap-model"}
    after = _with_epoch(_responses(), 1, skip=("plan",)) | {"plan@a1": [PLAN], interpret: [AMEND]}
    first = run_workflow(SCRIPT, args, responses)
    asked = first["return"]
    assert (asked["status"], asked["kind"]) == ("needs_human", kind), asked
    answers = await engine_answers(env, json.loads(json.dumps(asked)))
    second = run_workflow(SCRIPT, args | {"answers": answers}, responses | after)
    replan = [c for c in second["calls"] if c["label"] == "plan@a1"]
    assert len(replan) == 1 and replan[0]["model"] == "cheap-model"
    assert "Your previous plan was" in replan[0]["prompt"]
    assert "not consumed" not in json.dumps(second["return"])


async def test_engine_amend_answer_in_pinned_run_replans_on_plan_amend_model(env: Env) -> None:
    args = _args(plan_pinned=True) | {"plan_amend_model": "cheap-model"}
    responses = _responses(merge=[BLOCKED])
    after = _with_epoch(_responses(), 1, skip=("plan",))
    after |= {"plan@a1": [PLAN], "interpret-merge-1": [AMEND]}
    asked = run_workflow(SCRIPT, args, responses)["return"]
    assert (asked["status"], asked["kind"]) == ("needs_human", "merge_blocked"), asked
    answers = await engine_answers(env, json.loads(json.dumps(asked)))
    second = run_workflow(SCRIPT, args | {"answers": answers}, responses | after)
    replan = [c for c in second["calls"] if c["label"] == "plan@a1"]
    assert len(replan) == 1 and replan[0]["model"] == "cheap-model"
    assert "Your previous plan was" not in replan[0]["prompt"]
    assert "not consumed" not in json.dumps(second["return"])


async def _answer_round_trip(
    env: Env,
    kind: str,
    args: dict[str, Any],
    responses: dict[str, list[Any]],
    after: dict[str, list[Any]],
) -> None:
    first = run_workflow(SCRIPT, args, responses)
    asked = first["return"]
    assert (asked["status"], asked["kind"]) == ("needs_human", kind), asked

    answers = await engine_answers(env, json.loads(json.dumps(asked)))
    assert answers == [
        {"k": 1, "label": asked["stage"], "mode": engine_lifecycle.answer_mode(kind)}
    ]

    second = run_workflow(SCRIPT, args | {"answers": answers}, responses | after)
    ret = second["return"]
    assert ret["status"] == "completed", ret
    assert "not consumed" not in json.dumps(ret)
    assert second["calls"][: len(first["calls"]) - 1] == first["calls"][:-1]


async def _ask(env: Env, task_id: str, workflow_return: dict[str, Any], text: str) -> None:
    update: dict[str, Any] = {"status": "needs_human", "error": None}
    assert engine_lifecycle.apply_return(env.engine, update, workflow_return, None) is False
    async with write_tx() as db:
        await db.execute(
            "UPDATE tasks SET status = 'needs_human', question_json = ?, output_json = ? "
            "WHERE id = ?",
            (update["question_json"], update["output_json"], task_id),
        )
    answered = await env.engine.answer(task_id, text, "mcp")
    assert answered["status"] == "queued", answered


async def test_engine_reask_after_unclear_interpret(env: Env) -> None:
    """An unclear answer asks again at the same gate; the engine's second answer
    (k=2, same label and mode) is consumed after interpret-plan-1 replays."""
    unclear = {"action": "unclear", "extra_rounds": 0, "guidance": ""}
    args = _args(plan_gate=True)
    task_id = str((await submit(env, "Build it", agent="team-leader"))["task_id"])
    first = run_workflow(SCRIPT, args, _responses())
    await _ask(env, task_id, json.loads(json.dumps(first["return"])), "hmm")
    one = (await task_row(task_id)).args_dict["answers"]
    responses = _responses() | {"interpret-plan-1": [unclear]}
    second = run_workflow(SCRIPT, args | {"answers": one}, responses)
    reasked = second["return"]
    assert (reasked["status"], reasked["stage"]) == ("needs_human", "plan"), reasked
    await _ask(env, task_id, json.loads(json.dumps(reasked)), "approved")
    two = (await task_row(task_id)).args_dict["answers"]
    assert two == [
        {"k": 1, "label": "plan", "mode": "after"},
        {"k": 2, "label": "plan", "mode": "after"},
    ]
    after = _with_epoch(_responses(), 2, skip=("plan",)) | {
        "interpret-plan-1": [unclear],
        "interpret-plan-2": [GO],
    }
    third = run_workflow(SCRIPT, args | {"answers": two}, after)
    assert third["return"]["status"] == "completed", third["return"]
    assert third["calls"][:2] == second["calls"][:2]
