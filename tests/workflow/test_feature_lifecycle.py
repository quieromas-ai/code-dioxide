import ast
import re
import shutil
from pathlib import Path
from typing import Any

import jsonschema
import pytest

from tests.workflow.run import run_workflow

pytestmark = pytest.mark.skipif(
    shutil.which("node") is None, reason="node is required for the workflow harness tests"
)

SCRIPT = Path(__file__).resolve().parents[2] / "workflows" / "feature-lifecycle.js"
RUN_DIR = "/srv/dioxide/runs/t-1"
WORKTREE = "/srv/dioxide/worktrees/ab12cd34/t-1"

PLAN = {"steps": ["add the thing"], "acceptance": ["thing works"], "needs_deploy": True}
SETUP = {"head_sha": "base0", "reused": False, "exit_code": 0}
IMPL = {"commits": ["c1"], "tests_green": True, "head_sha": "h-impl"}
FIX = {"commits": ["c2"], "tests_green": True, "head_sha": "h-fix"}
COVERAGE = [{"path": "src/thing.py", "status": "reviewed", "reason": ""}]
APPROVE = {"verdict": "approve", "findings": [], "coverage": COVERAGE, "checks": []}
CHANGES = {
    "verdict": "changes", "findings": ["rename foo"], "coverage": COVERAGE, "checks": []
}  # fmt: skip
UNVERIFIED = {"mode": "none", "command": "", "log_path": ""}
GREEN = {
    "gate": "green", "failures": [], "evidence": "all passed", "head_sha": "h-qa", "checks": [],
    "verification": UNVERIFIED,
}  # fmt: skip
RED = {
    "gate": "red", "failures": ["test_bar fails"], "evidence": "1 failed", "head_sha": "h-x",
    "checks": [], "verification": UNVERIFIED,
}  # fmt: skip
DEPLOYED = {"deployed": True, "health_checks": ["health ok"]}
MERGED = {"merge_sha": "m1", "already_merged": False, "exit_code": 0}


def _args(**over: Any) -> dict[str, Any]:
    args: dict[str, Any] = {
        "task_id": "t-1",
        "run_dir": RUN_DIR,
        "repo": "/srv/repos/app",
        "base_branch": "main",
        "branch": "dioxide/feature-t1",
        "worktree": WORKTREE,
        "roles": {
            "planner": "lead",
            "implementer": "eng",
            "reviewers": ["rev-a"],
            "qa": "tester",
            "deployer": "ops",
        },
        "limits": {"review_rounds": 3, "qa_rounds": 3},
        "merge_strategy": "squash",
        "plan_gate": False,
        "plan_pinned": False,
        "answers": [],
    }
    args.update(over)
    return args


def _responses(**over: list[Any]) -> dict[str, list[Any]]:
    base: dict[str, list[Any]] = {
        "plan": [PLAN],
        "setup": [SETUP],
        "implement": [IMPL],
        "review-r1-rev-a": [APPROVE],
        "qa-r1": [GREEN],
        "deploy": [DEPLOYED],
        "merge": [MERGED],
    }
    base.update(over)
    return base


def _with_epoch(responses: dict[str, list[Any]], k: int, skip: tuple[str, ...]) -> dict[str, Any]:
    """Responses for labels after the k-th answer (``<label>@a<k>``), except ``skip``."""
    return {
        (label if label in skip else f"{label}@a{k}"): queue for label, queue in responses.items()
    }


def _run(args: dict[str, Any], responses: dict[str, list[Any]]) -> dict[str, Any]:
    """Run the lifecycle script; every run must give each call a unique label."""
    out = run_workflow(SCRIPT, args, responses)
    _assert_unique(out)
    return out


def _labels(out: dict[str, Any]) -> list[str]:
    return [c["label"] for c in out["calls"]]


def _call(out: dict[str, Any], label: str) -> dict[str, Any]:
    matches = [c for c in out["calls"] if c["label"] == label]
    assert len(matches) == 1, f"{label}: {len(matches)} calls"
    return matches[0]


def _assert_unique(out: dict[str, Any]) -> None:
    labels = _labels(out)
    assert len(labels) == len(set(labels)), labels


def test_meta_is_a_pure_literal() -> None:
    """The Workflow tool rejects a script whose ``meta`` holds any non-literal node (a string
    concatenation included) before running it."""
    source = SCRIPT.read_text(encoding="utf-8")
    found = re.search(r"^export const meta = (\{.*?^\});$", source, re.S | re.M)
    assert found, "no meta block"
    quoted = re.sub(r"([{,]\s*)([A-Za-z_]\w*)\s*:", r'\1"\2":', found.group(1))
    meta = ast.literal_eval(quoted)
    assert meta["name"] == "feature-lifecycle"
    assert isinstance(meta["description"], str)


def test_happy_path_order() -> None:
    roles = _args()["roles"] | {"reviewers": ["rev-a", "rev-b"]}
    out = _run(_args(roles=roles), _responses(**{"review-r1-rev-b": [APPROVE]}))
    assert _labels(out) == [
        "plan",
        "setup",
        "implement",
        "review-r1-rev-a",
        "review-r1-rev-b",
        "qa-r1",
        "deploy",
        "merge",
    ]
    assert [c["agentType"] for c in out["calls"]] == [
        "lead",
        None,
        "eng",
        "rev-a",
        "rev-b",
        "tester",
        "ops",
        None,
    ]
    assert all(c["schema"] is not None for c in out["calls"])
    assert out["return"] == {
        "status": "completed",
        "stage": "merge",
        "result": {
            "branch": "dioxide/feature-t1",
            "merge_sha": "m1",
            "gate": "green",
            "review": "approve",
        },
    }
    setup = _call(out, "setup")["prompt"]
    assert (
        f"bash '{RUN_DIR}/script/stage/setup.sh' '/srv/repos/app' 'main' "
        f"'dioxide/feature-t1' '{WORKTREE}'" in setup
    )
    assert "verbatim" in setup
    implement = _call(out, "implement")["prompt"]
    assert f"git -C '{WORKTREE}' log 'main..dioxide/feature-t1'" in implement
    merge = _call(out, "merge")["prompt"]
    assert (
        f"bash '{RUN_DIR}/script/stage/merge.sh' '/srv/repos/app' 'main' 'dioxide/feature-t1' "
        f"'{WORKTREE}' 'h-qa' 'squash' 't-1' '{RUN_DIR}/out/merge-subject.txt'" in merge
    )
    assert "verbatim" in merge
    for prompt in (setup, merge):
        assert "exit_code" in prompt and "makes no decision of its own" in prompt
    assert "are not plan steps" in _call(out, "plan")["prompt"]


def _is_script_stage(stage_label: str) -> bool:
    return stage_label.split("@")[0] in ("setup", "merge") or stage_label.startswith(
        ("interpret-", "verify-")
    )


def _assert_script_stages_role_less(out: dict[str, Any]) -> None:
    """setup/merge/interpret calls (any epoch) carry no agentType key; every other call has one."""
    for call in out["calls"]:
        script_stage = _is_script_stage(call["label"])
        assert ("agentType" in call["optionKeys"]) is not script_stage, call["label"]
        assert (call["agentType"] is None) is script_stage, call["label"]


def test_script_stages_run_without_a_role() -> None:
    _assert_script_stages_role_less(_run(_args(), _responses()))
    answers = [{"k": 1, "label": "plan", "mode": "after"}]
    go = {"action": "continue", "extra_rounds": 0, "guidance": ""}
    responses = _with_epoch(_responses(), 1, skip=("plan",))
    responses["interpret-plan-1"] = [go]
    out = _run(_args(plan_gate=True, answers=answers), responses)
    assert "setup@a1" in _labels(out) and "merge@a1" in _labels(out)
    _assert_script_stages_role_less(out)
    blocked = _run(_args(), _responses(merge=[BLOCKED]))
    _assert_script_stages_role_less(blocked)
    answers = [{"k": 1, "label": "merge", "mode": "after"}]
    requalified = _responses(merge=[BLOCKED]) | {
        "interpret-merge-1": [go],
        "qa-r1@a1": [GREEN],
        "merge@a1": [MERGED],
    }
    out = _run(_args(answers=answers), requalified)
    assert _labels(out)[-1] == "merge@a1"
    _assert_script_stages_role_less(out)


def _script_stage_runs(**over: Any) -> list[dict[str, Any]]:
    """Runs reaching setup/merge in several epochs: plain, after a plan gate, merge blocked
    and re-qualified."""
    go = {"action": "continue", "extra_rounds": 0, "guidance": ""}
    gate = _with_epoch(_responses(), 1, skip=("plan",)) | {"interpret-plan-1": [go]}
    requalified = _responses(merge=[BLOCKED]) | {
        "interpret-merge-1": [go], "qa-r1@a1": [GREEN], "merge@a1": [MERGED],
    }  # fmt: skip
    return [
        _run(_args(**over), _responses()),
        _run(_args(plan_gate=True, answers=[{"k": 1, "label": "plan", "mode": "after"}], **over),
             gate),
        _run(_args(answers=[{"k": 1, "label": "merge", "mode": "after"}], **over), requalified),
    ]  # fmt: skip


def test_script_model_only_on_script_stages() -> None:
    """``script_model`` is passed as ``model`` to setup, merge and interpret (every epoch) and to
    nothing else; without it no call has a model; prompts and every other option stay the same."""
    plain = _script_stage_runs()
    cheap = _script_stage_runs(script_model="haiku")
    for without, with_model in zip(plain, cheap, strict=True):
        assert _labels(without) == _labels(with_model)
        for a, b in zip(without["calls"], with_model["calls"], strict=True):
            script_stage = _is_script_stage(a["label"])
            assert a["model"] is None and "model" not in a["optionKeys"], a["label"]
            assert b["model"] == ("haiku" if script_stage else None), b["label"]
            assert ("model" in b["optionKeys"]) is script_stage, b["label"]
            assert b["prompt"] == a["prompt"] and b["agentType"] == a["agentType"]
            assert b["schema"] == a["schema"] and b["phase"] == a["phase"]
        assert without["return"] == with_model["return"]
    assert any("merge@a1" in _labels(out) for out in cheap)


def test_script_stages_take_no_guidance() -> None:
    answers = [{"k": 1, "label": "plan", "mode": "after"}]
    interpret = {"action": "continue", "extra_rounds": 0, "guidance": "do not push or merge"}
    responses = _with_epoch(_responses(), 1, skip=("plan",))
    responses["interpret-plan-1"] = [interpret]
    out = _run(_args(plan_gate=True, answers=answers), responses)
    assert out["return"]["status"] == "completed"
    assert "do not push or merge" in _call(out, "implement@a1")["prompt"]
    for label in ("setup@a1", "merge@a1"):
        prompt = _call(out, label)["prompt"]
        assert "do not push or merge" not in prompt, label
        assert "Human guidance" not in prompt and "plan" not in prompt.split("\n\n", 1)[1], label


def test_empty_guidance_adds_no_guidance_block() -> None:
    answers = [{"k": 1, "label": "plan", "mode": "after"}]
    for empty in ("", "  \n "):
        interpret = {"action": "continue", "extra_rounds": 0, "guidance": empty}
        responses = _with_epoch(_responses(), 1, skip=("plan",))
        responses["interpret-plan-1"] = [interpret]
        out = _run(_args(plan_gate=True, answers=answers), responses)
        assert out["return"]["status"] == "completed"
        assert not [c["label"] for c in out["calls"] if "Human guidance" in c["prompt"]]
    interp = _call(out, "interpret-plan-1")["prompt"]
    assert "empty string" in interp and "Never restate" in interp


def test_script_stage_nonzero_exit_stage_failed() -> None:
    setup = {"head_sha": "", "exit_code": 2, "error": "usage: setup.sh"}
    out = _run(_args(), _responses(setup=[setup]))
    assert (out["return"]["status"], out["return"]["stage"]) == ("stage_failed", "setup")
    assert out["return"]["error"] == "usage: setup.sh"

    merge = {"already_merged": False, "exit_code": 1}
    out = _run(_args(), _responses(merge=[merge]))
    ret = out["return"]
    assert (ret["status"], ret["stage"]) == ("stage_failed", "merge")
    assert ret["error"] == "stage script exited 1"


def test_script_stage_without_exit_code_stage_failed() -> None:
    for over in ({"setup": [{"head_sha": "base0"}]}, {"merge": [{"merge_sha": "m1"}]}):
        out = _run(_args(), _responses(**over))
        ret = out["return"]
        assert (ret["status"], ret["stage"]) == ("stage_failed", next(iter(over)))
        assert "did not return the script's result" in ret["error"]


def test_merge_needs_human_without_reason_stage_failed() -> None:
    for refusal in (
        {"already_merged": False, "needs_human": True, "exit_code": 0},
        {"already_merged": False, "needs_human": True, "reason": " ", "exit_code": 0},
        {"already_merged": False, "needs_human": True, "reason": "unsure", "exit_code": 3},
    ):
        out = _run(_args(), _responses(merge=[refusal]))
        ret = out["return"]
        assert (ret["status"], ret["stage"]) == ("stage_failed", "merge"), refusal
        assert "kind" not in ret


def test_no_deploy_without_deployer() -> None:
    roles = _args()["roles"] | {"deployer": None}
    out = _run(_args(roles=roles), _responses())
    assert "deploy" not in _labels(out)
    assert out["return"]["status"] == "completed"

    no_need = _responses(plan=[PLAN | {"needs_deploy": False}])
    out = _run(_args(), no_need)
    assert "deploy" not in _labels(out)
    assert out["return"]["status"] == "completed"


def test_review_prompt_states_the_coverage_contract() -> None:
    review = _call(_run(_args(), _responses()), "review-r1-rev-a")["prompt"]
    assert f"git -C '{WORKTREE}' diff --name-only 'main...dioxide/feature-t1'" in review
    assert "Do not narrow that diff by pathspec" in review
    assert "tests, fakes and other non-production paths are in scope" in review
    assert "Every listed path gets a coverage entry" in review
    assert "Files added on the branch (git status A), including new test files" in review
    assert "--stat output is not a review of it" in review
    assert "A generated file may be skipped with a reason" in review


def test_review_schema_requires_coverage() -> None:
    schema = _call(_run(_args(), _responses()), "review-r1-rev-a")["schema"]
    jsonschema.validate(APPROVE, schema)
    skipped = {"path": "docs/openapi.json", "status": "skipped", "reason": "generated"}
    jsonschema.validate(APPROVE | {"coverage": [*COVERAGE, skipped]}, schema)
    jsonschema.validate(APPROVE | {"coverage": [{"path": "a.py", "status": "reviewed"}]}, schema)
    for bad in (
        {"verdict": "approve", "findings": [], "checks": []},
        APPROVE | {"coverage": [{"path": "a.py", "status": "glanced", "reason": ""}]},
        APPROVE | {"coverage": [{"path": "a.py", "reason": "generated"}]},
        APPROVE | {"coverage": [{"status": "reviewed"}]},
    ):
        with pytest.raises(jsonschema.ValidationError):
            jsonschema.validate(bad, schema)


CHECK = {"command": "make test", "result": "pass", "source": "executed"}


@pytest.mark.parametrize("label", ["review-r1-rev-a", "qa-r1"])
def test_schemas_require_a_checks_list(label: str) -> None:
    schema = _call(_run(_args(), _responses()), label)["schema"]
    sample = APPROVE if label.startswith("review") else GREEN
    without = {k: v for k, v in sample.items() if k != "checks"} | (
        {"head_sha": "a" * 40} if label == "qa-r1" else {}
    )
    assert "checks" in schema["required"]
    with pytest.raises(jsonschema.ValidationError):
        jsonschema.validate(without, schema)
    jsonschema.validate(without | {"checks": []}, schema)
    optional = CHECK | {"evidence_path": "/x/verify.log", "tests_executed": 0}
    jsonschema.validate(without | {"checks": [CHECK, optional]}, schema)
    for source in ("executed", "cached", "reused", "not_verified"):
        jsonschema.validate(without | {"checks": [CHECK | {"source": source}]}, schema)
    for result in ("pass", "fail", "not_run"):
        jsonschema.validate(without | {"checks": [CHECK | {"result": result}]}, schema)
    bad_entries = [
        CHECK | {"source": "trust-me"}, CHECK | {"result": "maybe"},
        CHECK | {"tests_executed": -1}, CHECK | {"tests_executed": 1.5},
        {k: v for k, v in CHECK.items() if k != "command"},
        {k: v for k, v in CHECK.items() if k != "result"},
        {k: v for k, v in CHECK.items() if k != "source"},
    ]  # fmt: skip
    for entry in bad_entries:
        with pytest.raises(jsonschema.ValidationError):
            jsonschema.validate(without | {"checks": [entry]}, schema)


@pytest.mark.parametrize("label", ["review-r1-rev-a", "qa-r1"])
def test_review_and_qa_prompts_share_the_claims_wording(label: str) -> None:
    prompt = _call(_run(_args(), _responses()), label)["prompt"]
    flat = " ".join(prompt.split())
    assert "Every test or linter result you mention goes into checks" in flat
    assert "copy the command exactly as you ran it" in flat
    for source in ("executed", "cached", "reused", "not_verified"):
        assert source in flat
    assert "evidence_path" in flat and "tests_executed" in flat
    assert "Not re-running tests is acceptable when you say so" in flat
    assert (
        "A test run that executed zero tests is not a pass (for example a runner that reports "
        "no tests ran). Fix the invocation and re-run, or record the check as not_verified."
    ) in flat
    assert "Fill tests_executed when the runner prints a count" in flat
    assert (
        "A check you could not run at all (no device or simulator, a missing tool) has result "
        "not_run and source not_verified, never fail; say why in evidence."
    ) in flat
    for runner in ("pytest", "gradle", "--rerun-tasks"):
        assert runner not in prompt.lower()


def test_qa_prompt_keeps_evidence_and_the_checks_do_not_replace_it() -> None:
    qa = _call(_run(_args(), _responses()), "qa-r1")
    assert "evidence" in qa["schema"]["required"]
    assert "evidence" in qa["prompt"]


def test_review_loop_then_approve() -> None:
    roles = _args()["roles"] | {"reviewers": ["rev-a", "rev-b"]}
    responses = _responses(
        **{
            "review-r1-rev-a": [APPROVE],
            "review-r1-rev-b": [CHANGES],
            "fix-r1": [FIX],
            "review-r2-rev-a": [APPROVE],
            "review-r2-rev-b": [APPROVE],
        }
    )
    out = _run(_args(roles=roles), responses)
    assert _labels(out)[2:8] == [
        "implement",
        "review-r1-rev-a",
        "review-r1-rev-b",
        "fix-r1",
        "review-r2-rev-a",
        "review-r2-rev-b",
    ]
    fix = _call(out, "fix-r1")
    assert fix["agentType"] == "eng"
    assert "rename foo" in fix["prompt"] and "rev-b" in fix["prompt"]
    assert out["return"]["status"] == "completed"
    assert out["return"]["result"]["review"] == "approve"


def test_rounds_exhausted_gate_ask() -> None:
    limits = {"review_rounds": 2, "qa_rounds": 3}
    responses = _responses(
        **{
            "review-r1-rev-a": [CHANGES],
            "fix-r1": [FIX],
            "review-r2-rev-a": [CHANGES],
            "fix-r2": [FIX],
        }
    )
    first = _run(_args(limits=limits), responses)
    assert _labels(first) == [
        "plan",
        "setup",
        "implement",
        "review-r1-rev-a",
        "fix-r1",
        "review-r2-rev-a",
    ]
    ret = first["return"]
    assert ret["status"] == "needs_human"
    assert ret["stage"] == "review-r2"
    assert ret["kind"] == "rounds_exhausted"
    assert "rename foo" in ret["question"]

    answers = [{"k": 1, "label": "review-r2", "mode": "after"}]
    interpret = {"action": "continue", "extra_rounds": 1, "guidance": "accept the naming"}
    resumed = responses | {
        "interpret-review-r2-1": [interpret],
        "review-r1-rev-a@a1": [APPROVE],
        "qa-r1@a1": [GREEN],
        "deploy@a1": [DEPLOYED],
        "merge@a1": [MERGED],
    }
    second = _run(_args(limits=limits, answers=answers), resumed)
    assert second["calls"][:6] == first["calls"]
    assert _labels(second)[6:] == [
        "interpret-review-r2-1",
        "review-r1-rev-a@a1",
        "qa-r1@a1",
        "deploy@a1",
        "merge@a1",
    ]
    assert f"{RUN_DIR}/inputs/answers/1.md" in second["calls"][6]["prompt"]
    assert "accept the naming" in _call(second, "review-r1-rev-a@a1")["prompt"]
    assert second["return"]["status"] == "completed"

    # extra_rounds bounds the new epoch: one more failed round asks again, without a fix
    again = resumed | {"review-r1-rev-a@a1": [CHANGES], "fix-r1@a1": [FIX]}
    third = _run(_args(limits=limits, answers=answers), again)
    assert _labels(third)[-1] == "review-r1-rev-a@a1"
    assert third["return"]["stage"] == "review-r1@a1"
    assert third["return"]["kind"] == "rounds_exhausted"


def test_qa_red_fix_green() -> None:
    responses = _responses(
        **{"qa-r1": [RED], "qa-fix-r1": [FIX], "qa-r2": [GREEN | {"head_sha": "h-qa2"}]}
    )
    out = _run(_args(), responses)
    assert _labels(out)[4:] == ["qa-r1", "qa-fix-r1", "qa-r2", "deploy", "merge"]
    qa_fix = _call(out, "qa-fix-r1")
    assert qa_fix["agentType"] == "eng"
    assert "test_bar fails" in qa_fix["prompt"]
    assert "'h-qa2' 'squash'" in _call(out, "merge")["prompt"]
    assert out["return"]["result"]["gate"] == "green"


def test_plan_gate_then_answer_plan_prompt_identical() -> None:
    first = _run(_args(plan_gate=True), _responses())
    assert _labels(first) == ["plan"]
    ret = first["return"]
    assert (ret["status"], ret["stage"], ret["kind"]) == ("needs_human", "plan", "plan_approval")
    assert "add the thing" in ret["question"]

    answers = [{"k": 1, "label": "plan", "mode": "after"}]
    interpret = {"action": "continue", "extra_rounds": 0, "guidance": "keep it small"}
    responses = _with_epoch(_responses(), 1, skip=("plan",))
    responses["interpret-plan-1"] = [interpret]
    second = _run(_args(plan_gate=True, answers=answers), responses)
    assert second["calls"][0] == first["calls"][0]
    assert _labels(second)[:3] == ["plan", "interpret-plan-1", "setup@a1"]
    interp = second["calls"][1]
    assert interp["agentType"] is None
    assert f"{RUN_DIR}/inputs/answers/1.md" in interp["prompt"]
    assert "keep it small" in _call(second, "implement@a1")["prompt"]
    assert second["return"]["status"] == "completed"
    _assert_unique(second)


def test_rerun_ask_reruns_only_that_stage() -> None:
    asks = {"needs_human": {"question": "Which storage backend?"}}
    first = _run(_args(), _responses(implement=[IMPL | asks]))
    assert _labels(first) == ["plan", "setup", "implement"]
    ret = first["return"]
    assert (ret["status"], ret["stage"], ret["kind"]) == ("needs_human", "implement", "question")
    assert ret["question"] == "Which storage backend?"

    answers = [{"k": 1, "label": "implement", "mode": "rerun"}]
    responses = _with_epoch(_responses(), 1, skip=("plan", "setup"))
    second = _run(_args(answers=answers), responses)
    assert second["calls"][:2] == first["calls"][:2]
    assert _labels(second) == [
        "plan",
        "setup",
        "implement@a1",
        "review-r1-rev-a@a1",
        "qa-r1@a1",
        "deploy@a1",
        "merge@a1",
    ]
    rerun = second["calls"][2]["prompt"]
    original = first["calls"][2]["prompt"]
    assert rerun.startswith(original)
    assert f"{RUN_DIR}/inputs/answers/1.md" in rerun[len(original) :]
    assert not any(label.startswith("interpret-") for label in _labels(second))
    assert second["return"]["status"] == "completed"


def test_two_asks_epochs_and_prior_prompts_identical() -> None:
    asks = {"needs_human": {"question": "Which storage backend?"}}
    first = _run(_args(plan_gate=True), _responses())
    assert first["return"]["kind"] == "plan_approval"

    one = [{"k": 1, "label": "plan", "mode": "after"}]
    interpret = {"action": "continue", "extra_rounds": 0, "guidance": ""}
    epoch1 = _with_epoch(_responses(implement=[IMPL | asks]), 1, skip=("plan",))
    epoch1["interpret-plan-1"] = [interpret]
    second = _run(_args(plan_gate=True, answers=one), epoch1)
    assert _labels(second) == ["plan", "interpret-plan-1", "setup@a1", "implement@a1"]
    assert second["return"]["stage"] == "implement@a1"
    assert second["return"]["kind"] == "question"

    two = one + [{"k": 2, "label": "implement@a1", "mode": "rerun"}]
    epoch2 = _with_epoch(_responses(), 2, skip=("plan",))
    epoch2 |= {"interpret-plan-1": [interpret], "setup@a1": [SETUP]}
    third = _run(_args(plan_gate=True, answers=two), epoch2)
    assert second["calls"][0] == first["calls"][0]
    assert third["calls"][:3] == second["calls"][:3]
    assert _labels(third)[3:] == [
        "implement@a2",
        "review-r1-rev-a@a2",
        "qa-r1@a2",
        "deploy@a2",
        "merge@a2",
    ]
    rerun = third["calls"][3]["prompt"]
    assert rerun.startswith(second["calls"][3]["prompt"])
    assert f"{RUN_DIR}/inputs/answers/2.md" in rerun
    assert third["return"]["status"] == "completed"
    _assert_unique(third)


def test_amend_replans_with_epoch_labels_unique() -> None:
    one = [{"k": 1, "label": "plan", "mode": "after"}]
    amend = {"action": "amend", "extra_rounds": 0, "guidance": "split the second step"}
    responses = _responses() | {"interpret-plan-1": [amend], "plan@a1": [PLAN]}
    second = _run(_args(plan_gate=True, answers=one), responses)
    assert _labels(second) == ["plan", "interpret-plan-1", "plan@a1"]
    assert "split the second step" in second["calls"][2]["prompt"]
    assert "split the second step" not in second["calls"][0]["prompt"]
    ret = second["return"]
    assert (ret["status"], ret["stage"], ret["kind"]) == ("needs_human", "plan@a1", "plan_approval")

    two = one + [{"k": 2, "label": "plan@a1", "mode": "after"}]
    go = {"action": "continue", "extra_rounds": 0, "guidance": ""}
    responses = _with_epoch(_responses(), 2, skip=("plan",))
    responses |= {"interpret-plan-1": [amend], "plan@a1": [PLAN], "interpret-plan@a1-2": [go]}
    third = _run(_args(plan_gate=True, answers=two), responses)
    assert third["calls"][:3] == second["calls"]
    assert _labels(third)[3:5] == ["interpret-plan@a1-2", "setup@a2"]
    assert third["return"]["status"] == "completed"
    _assert_unique(third)


def test_abort_cancelled() -> None:
    one = [{"k": 1, "label": "plan", "mode": "after"}]
    abort = {"action": "abort", "extra_rounds": 0, "guidance": ""}
    out = _run(_args(plan_gate=True, answers=one), _responses() | {"interpret-plan-1": [abort]})
    assert _labels(out) == ["plan", "interpret-plan-1"]
    assert out["return"]["status"] == "cancelled"
    assert out["return"]["stage"] == "interpret-plan-1"


def test_plan_pinned_skips_plan() -> None:
    out = _run(_args(plan_pinned=True, plan_gate=True), _responses())
    assert _labels(out) == ["setup", "implement", "review-r1-rev-a", "qa-r1", "deploy", "merge"]
    plan_ref = f"{RUN_DIR}/inputs/plan.json"
    assert plan_ref in _call(out, "implement")["prompt"]
    assert plan_ref in _call(out, "deploy")["prompt"]
    assert out["return"]["status"] == "completed"


def test_null_agent_stage_failed() -> None:
    out = _run(_args(), _responses(implement=[]))
    assert _labels(out) == ["plan", "setup", "implement"]
    assert out["return"]["status"] == "stage_failed"
    assert out["return"]["stage"] == "implement"

    roles = _args()["roles"] | {"reviewers": ["rev-a", "rev-b"]}
    out = _run(_args(roles=roles), _responses())
    assert out["return"]["status"] == "stage_failed"
    assert out["return"]["stage"] == "review-r1-rev-b"
    assert "qa-r1" not in _labels(out)


def test_mismatched_answer_stage_failed() -> None:
    answers = [{"k": 1, "label": "merge", "mode": "after"}]
    out = _run(_args(plan_gate=True, answers=answers), _responses())
    assert _labels(out) == ["plan"]
    assert out["return"]["status"] == "stage_failed"
    assert out["return"]["stage"] == "plan"


def test_prompts_reference_inputs_not_content() -> None:
    """Inputs reach stages only as paths: args carry no brief/plan/answer text (see
    test_args_deterministic_and_small), so this checks the path references and the preamble."""
    one = [{"k": 1, "label": "plan", "mode": "after"}]
    interpret = {"action": "continue", "extra_rounds": 0, "guidance": ""}
    responses = _with_epoch(_responses(), 1, skip=("plan",))
    responses["interpret-plan-1"] = [interpret]
    out = _run(_args(plan_gate=True, answers=one), responses)
    assert out["return"]["status"] == "completed"
    brief_ref = f"{RUN_DIR}/inputs/brief.md"
    preamble = out["calls"][0]["prompt"].split("\n\n", 1)[0]
    assert WORKTREE in preamble and "t-1" in preamble
    for call in out["calls"]:
        assert call["prompt"].startswith(preamble), call["label"]
    for label in ("plan", "implement@a1", "review-r1-rev-a@a1", "qa-r1@a1"):
        assert brief_ref in _call(out, label)["prompt"], label
    assert f"{RUN_DIR}/inputs/answers/1.md" in _call(out, "interpret-plan-1")["prompt"]

    pinned = _run(_args(plan_pinned=True), _responses())
    for label in ("implement", "review-r1-rev-a", "qa-r1", "deploy"):
        assert f"{RUN_DIR}/inputs/plan.json" in _call(pinned, label)["prompt"], label


def test_setup_failure_stage_failed() -> None:
    failure = {"head_sha": "", "exit_code": 1, "error": "setup.sh: not a git repository"}
    out = _run(_args(), _responses(setup=[failure]))
    assert _labels(out) == ["plan", "setup"]
    ret = out["return"]
    assert (ret["status"], ret["stage"]) == ("stage_failed", "setup")
    assert ret["error"] == "setup.sh: not a git repository"

    out = _run(_args(), _responses(setup=[{"head_sha": "", "exit_code": 0}]))
    assert _labels(out) == ["plan", "setup"]
    assert out["return"]["status"] == "stage_failed"


def test_merge_without_sha_stage_failed() -> None:
    out = _run(_args(), _responses(merge=[{"already_merged": False, "exit_code": 0}]))
    ret = out["return"]
    assert (ret["status"], ret["stage"]) == ("stage_failed", "merge")
    assert "merge_sha" not in ret["result"]

    errored = {
        "already_merged": False,
        "merge_sha": "m1",
        "exit_code": 0,
        "error": "merge.sh: worktree not found",
    }
    out = _run(_args(), _responses(merge=[errored]))
    ret = out["return"]
    assert (ret["status"], ret["error"]) == ("stage_failed", "merge.sh: worktree not found")

    pr_url = {"already_merged": False, "pr_url": "u", "exit_code": 0}
    pr = _run(_args(), _responses(merge=[pr_url]))
    assert pr["return"]["status"] == "completed"
    assert pr["return"]["result"]["pr_url"] == "u"


BLOCKED = {
    "already_merged": False,
    "needs_human": True,
    "reason": "branch tip moved after QA",
    "exit_code": 0,
}


def test_merge_blocked_continue_requalifies_then_merges() -> None:
    first = _run(_args(), _responses(merge=[BLOCKED]))
    assert _labels(first)[-1] == "merge"
    ret = first["return"]
    assert (ret["status"], ret["stage"], ret["kind"]) == ("needs_human", "merge", "merge_blocked")
    assert "branch tip moved after QA" in ret["question"]

    answers = [{"k": 1, "label": "merge", "mode": "after"}]
    go = {"action": "continue", "extra_rounds": 0, "guidance": ""}
    responses = _responses(merge=[BLOCKED]) | {
        "interpret-merge-1": [go],
        "qa-r1@a1": [GREEN | {"head_sha": "h-qa3"}],
        "merge@a1": [MERGED],
    }
    second = _run(_args(answers=answers), responses)
    assert second["calls"][: len(first["calls"])] == first["calls"]
    assert _labels(second)[len(first["calls"]) :] == ["interpret-merge-1", "qa-r1@a1", "merge@a1"]
    assert "'h-qa3' 'squash'" in _call(second, "merge@a1")["prompt"]
    assert second["return"]["status"] == "completed"
    assert second["return"]["stage"] == "merge@a1"
    _assert_unique(second)


def test_merge_blocked_abort_cancelled() -> None:
    answers = [{"k": 1, "label": "merge", "mode": "after"}]
    abort = {"action": "abort", "extra_rounds": 0, "guidance": ""}
    responses = _responses(merge=[BLOCKED]) | {"interpret-merge-1": [abort]}
    out = _run(_args(answers=answers), responses)
    assert _labels(out)[-2:] == ["merge", "interpret-merge-1"]
    assert (out["return"]["status"], out["return"]["stage"]) == ("cancelled", "interpret-merge-1")


ASKS = {"needs_human": {"question": "Keep the public name?"}}


def test_rerun_ask_inside_loop_restarts_rounds() -> None:
    limits = {"review_rounds": 2, "qa_rounds": 3}
    responses = _responses(**{"review-r1-rev-a": [CHANGES], "fix-r1": [FIX | ASKS]})
    first = _run(_args(limits=limits), responses)
    assert _labels(first)[-1] == "fix-r1"
    assert (first["return"]["stage"], first["return"]["kind"]) == ("fix-r1", "question")

    answers = [{"k": 1, "label": "fix-r1", "mode": "rerun"}]
    resumed = responses | {
        "fix-r1@a1": [FIX],
        "review-r2-rev-a@a1": [CHANGES],
        "fix-r2@a1": [FIX],
    }
    second = _run(_args(limits=limits, answers=answers), resumed)
    assert second["calls"][:4] == first["calls"][:4]
    assert _labels(second)[4:] == ["fix-r1@a1", "review-r2-rev-a@a1"]
    assert second["calls"][4]["prompt"].startswith(first["calls"][4]["prompt"])
    # the re-run fix is round 1 of epoch 1's budget of 2, so r2 exhausts it
    ret = second["return"]
    assert (ret["status"], ret["stage"], ret["kind"]) == (
        "needs_human",
        "review-r2@a1",
        "rounds_exhausted",
    )

    approved = resumed | {
        "review-r2-rev-a@a1": [APPROVE],
        "qa-r1@a1": [GREEN],
        "deploy@a1": [DEPLOYED],
        "merge@a1": [MERGED],
    }
    third = _run(_args(limits=limits, answers=answers), approved)
    assert _labels(third)[5:] == ["review-r2-rev-a@a1", "qa-r1@a1", "deploy@a1", "merge@a1"]
    assert third["return"]["status"] == "completed"


def test_rerun_ask_inside_qa_loop_restarts_budget() -> None:
    limits = {"review_rounds": 3, "qa_rounds": 2}
    responses = _responses(**{"qa-r1": [RED], "qa-fix-r1": [FIX | ASKS]})
    first = _run(_args(limits=limits), responses)
    assert (first["return"]["stage"], first["return"]["kind"]) == ("qa-fix-r1", "question")

    answers = [{"k": 1, "label": "qa-fix-r1", "mode": "rerun"}]
    resumed = responses | {"qa-fix-r1@a1": [FIX], "qa-r2@a1": [RED], "qa-fix-r2@a1": [FIX]}
    second = _run(_args(limits=limits, answers=answers), resumed)
    assert second["calls"][:5] == first["calls"][:5]
    assert _labels(second)[5:] == ["qa-fix-r1@a1", "qa-r2@a1"]
    ret = second["return"]
    assert (ret["stage"], ret["kind"]) == ("qa-r2@a1", "rounds_exhausted")


def test_rerun_ask_raised_by_qa_stage() -> None:
    limits = {"review_rounds": 3, "qa_rounds": 2}
    responses = _responses(**{"qa-r1": [RED], "qa-fix-r1": [FIX], "qa-r2": [RED | ASKS]})
    first = _run(_args(limits=limits), responses)
    assert (first["return"]["stage"], first["return"]["kind"]) == ("qa-r2", "question")

    answers = [{"k": 1, "label": "qa-r2", "mode": "rerun"}]
    resumed = responses | {
        "qa-r2@a1": [RED],
        "qa-fix-r2@a1": [FIX],
        "qa-r3@a1": [RED],
        "qa-fix-r3@a1": [FIX],
    }
    second = _run(_args(limits=limits, answers=answers), resumed)
    assert second["calls"][:6] == first["calls"][:6]
    assert _labels(second)[6:] == ["qa-r2@a1", "qa-fix-r2@a1", "qa-r3@a1"]
    assert second["calls"][6]["prompt"].startswith(first["calls"][6]["prompt"])
    ret = second["return"]
    assert (ret["stage"], ret["kind"]) == ("qa-r3@a1", "rounds_exhausted")

    green = resumed | {
        "qa-r2@a1": [GREEN | {"head_sha": "h-qa9"}],
        "deploy@a1": [DEPLOYED],
        "merge@a1": [MERGED],
    }
    third = _run(_args(limits=limits, answers=answers), green)
    assert _labels(third)[6:] == ["qa-r2@a1", "deploy@a1", "merge@a1"]
    assert "'h-qa9' 'squash'" in _call(third, "merge@a1")["prompt"]


def test_rerun_ask_raised_by_reviewer() -> None:
    roles = _args()["roles"] | {"reviewers": ["rev-a", "rev-b"]}
    responses = _responses(**{"review-r1-rev-b": [APPROVE | ASKS]})
    first = _run(_args(roles=roles), responses)
    assert (first["return"]["stage"], first["return"]["kind"]) == ("review-r1-rev-b", "question")

    answers = [{"k": 1, "label": "review-r1-rev-b", "mode": "rerun"}]
    resumed = _with_epoch(_responses(**{"review-r1-rev-b": [APPROVE]}), 1, ("plan", "setup"))
    resumed["implement"] = [IMPL]
    second = _run(_args(roles=roles, answers=answers), resumed)
    assert second["calls"][:3] == first["calls"][:3]
    assert _labels(second)[3:5] == ["review-r1-rev-a@a1", "review-r1-rev-b@a1"]
    assert second["calls"][3]["prompt"] == first["calls"][3]["prompt"]
    assert second["calls"][4]["prompt"].startswith(first["calls"][4]["prompt"])
    assert f"{RUN_DIR}/inputs/answers/1.md" in second["calls"][4]["prompt"]
    assert second["return"]["status"] == "completed"


def test_rerun_ask_raised_by_deploy() -> None:
    first = _run(_args(), _responses(deploy=[DEPLOYED | ASKS]))
    assert (first["return"]["stage"], first["return"]["kind"]) == ("deploy", "question")

    answers = [{"k": 1, "label": "deploy", "mode": "rerun"}]
    resumed = _responses() | {"deploy@a1": [DEPLOYED], "merge@a1": [MERGED]}
    second = _run(_args(answers=answers), resumed)
    assert second["calls"][:5] == first["calls"][:5]
    assert _labels(second)[5:] == ["deploy@a1", "merge@a1"]
    assert second["calls"][5]["prompt"].startswith(first["calls"][5]["prompt"])
    assert second["return"]["status"] == "completed"


def test_qa_rounds_exhausted_continue_replays_prefix() -> None:
    limits = {"review_rounds": 3, "qa_rounds": 1}
    responses = _responses(**{"qa-r1": [RED], "qa-fix-r1": [FIX]})
    first = _run(_args(limits=limits), responses)
    assert "qa-fix-r1" not in _labels(first)
    ret = first["return"]
    assert (ret["stage"], ret["kind"]) == ("qa-r1", "rounds_exhausted")
    assert "test_bar fails" in ret["question"]

    answers = [{"k": 1, "label": "qa-r1", "mode": "after"}]
    go = {"action": "continue", "extra_rounds": 0, "guidance": ""}
    resumed = responses | {
        "interpret-qa-r1-1": [go],
        "qa-r1@a1": [GREEN],
        "deploy@a1": [DEPLOYED],
        "merge@a1": [MERGED],
    }
    second = _run(_args(limits=limits, answers=answers), resumed)
    assert second["calls"][: len(first["calls"])] == first["calls"]
    assert _labels(second)[len(first["calls"]) :] == [
        "interpret-qa-r1-1",
        "qa-r1@a1",
        "deploy@a1",
        "merge@a1",
    ]
    assert second["return"]["status"] == "completed"


def test_inlined_results_key_order_does_not_change_prompts() -> None:
    reordered = {key: PLAN[key] for key in reversed(list(PLAN))}
    assert list(reordered) != list(PLAN)
    a = _run(_args(), _responses())
    b = _run(_args(), _responses(plan=[reordered]))
    assert [c["prompt"] for c in a["calls"]] == [c["prompt"] for c in b["calls"]]


def test_unconsumed_answer_at_completion_stage_failed() -> None:
    answers = [{"k": 1, "label": "nowhere", "mode": "after"}]
    out = _run(_args(answers=answers), _responses())
    assert _labels(out)[-1] == "merge"
    ret = out["return"]
    assert (ret["status"], ret["stage"]) == ("stage_failed", "merge")
    assert "answer 1" in ret["error"] and "not consumed" in ret["error"]


def test_rounds_limit_one_asks_with_current_items_without_fix() -> None:
    limits = {"review_rounds": 1, "qa_rounds": 3}
    fixed = {"verdict": "changes", "findings": ["stale after fix"]}
    responses = _responses(**{"review-r1-rev-a": [CHANGES], "fix-r1": [FIX]})
    responses["review-r2-rev-a"] = [fixed]
    first = _run(_args(limits=limits), responses)
    assert _labels(first) == ["plan", "setup", "implement", "review-r1-rev-a"]
    ret = first["return"]
    assert (ret["status"], ret["stage"], ret["kind"]) == (
        "needs_human",
        "review-r1",
        "rounds_exhausted",
    )
    assert "rename foo" in ret["question"] and "after 1 round(s)" in ret["question"]

    answers = [{"k": 1, "label": "review-r1", "mode": "after"}]
    go = {"action": "continue", "extra_rounds": 0, "guidance": ""}
    resumed = responses | {
        "interpret-review-r1-1": [go],
        "review-r1-rev-a@a1": [CHANGES],
    }
    second = _run(_args(limits=limits, answers=answers), resumed)
    assert second["calls"][:4] == first["calls"]
    assert _labels(second)[4:] == ["interpret-review-r1-1", "review-r1-rev-a@a1"]
    assert (second["return"]["stage"], second["return"]["kind"]) == (
        "review-r1@a1",
        "rounds_exhausted",
    )


FULL_SHA = r"^[0-9a-f]{40,64}$"


def test_head_sha_schemas_require_full_sha() -> None:
    out = _run(_args(), _responses(**{"qa-r1": [RED], "qa-fix-r1": [FIX], "qa-r2": [GREEN]}))
    for label in ("implement", "qa-fix-r1", "qa-r1"):
        call = _call(out, label)
        assert call["schema"]["properties"]["head_sha"]["pattern"] == FULL_SHA, label
        assert f"full sha printed by `git -C '{WORKTREE}' rev-parse HEAD`" in call["prompt"], label


def test_interpret_prompt_amend_guidance_sentence() -> None:
    answers = [{"k": 1, "label": "plan", "mode": "after"}]
    go = {"action": "continue", "extra_rounds": 0, "guidance": ""}
    responses = _with_epoch(_responses(), 1, skip=("plan",))
    responses["interpret-plan-1"] = [go]
    out = _run(_args(plan_gate=True, answers=answers), responses)
    interp = _call(out, "interpret-plan-1")["prompt"]
    assert "For amend, guidance carries the changes the human asked for." in interp


# Working policy belongs to the user's agent definitions and settings, never to dioxide.
POLICY_DENYLIST = (
    "with tests",
    "review lens",
    "review focus",
    "focus on",
    "evidence format",
    "format your evidence",
    "conventional commit",
    "co-authored",
    "signed-off-by",
    "--permission-mode",
    "--allowedtools",
    "--dangerously",
)


def test_workflows_carry_no_working_policy() -> None:
    root = SCRIPT.parent
    files = sorted(p for p in root.rglob("*") if p.is_file())
    assert SCRIPT in files and root / "stage" / "merge.sh" in files
    for path in files:
        text = path.read_text(encoding="utf-8").lower()
        for phrase in POLICY_DENYLIST:
            assert phrase not in text, f"{path.name}: {phrase!r}"


def test_qa_prompt_names_evidence_dir() -> None:
    responses = _responses(
        **{"qa-r1": [RED], "qa-fix-r1": [FIX], "qa-r2": [GREEN | {"head_sha": "h-qa2"}]}
    )
    out = _run(_args(), responses)
    for label in ("qa-r1", "qa-r2"):
        prompt = _call(out, label)["prompt"]
        assert "Do not modify files or commits, with one exception: create the directory " in prompt
        assert f"{RUN_DIR}/out/evidence/{label}/ and save every evidence file" in prompt
        assert "(screenshots, logs) there; it is the only place you may write." in prompt
        assert "your evidence with the paths of those files" in prompt


# -- interpret: no role, script model, "unclear" asks again ---------------------------------------
GO2 = {"action": "continue", "extra_rounds": 0, "guidance": ""}
UNCLEAR = {"action": "unclear", "extra_rounds": 0, "guidance": ""}
PLAN_ANSWER = [{"k": 1, "label": "plan", "mode": "after"}]


def test_interpret_runs_role_less_on_script_model() -> None:
    responses = _with_epoch(_responses(), 1, skip=("plan",)) | {"interpret-plan-1": [GO2]}
    out = _run(_args(plan_gate=True, answers=PLAN_ANSWER, script_model="haiku"), responses)
    call = _call(out, "interpret-plan-1")
    assert "agentType" not in call["optionKeys"] and call["agentType"] is None
    assert call["model"] == "haiku"
    assert call["schema"]["properties"]["action"]["enum"] == [
        "continue", "amend", "abort", "unclear",
    ]  # fmt: skip
    assert "unclear" in call["prompt"] and f"{RUN_DIR}/inputs/answers/1.md" in call["prompt"]
    assert out["return"]["status"] == "completed"


def test_interpret_without_script_model_passes_no_model() -> None:
    responses = _with_epoch(_responses(), 1, skip=("plan",)) | {"interpret-plan-1": [GO2]}
    out = _run(_args(plan_gate=True, answers=PLAN_ANSWER), responses)
    call = _call(out, "interpret-plan-1")
    assert "model" not in call["optionKeys"] and "agentType" not in call["optionKeys"]


def test_interpret_unclear_asks_again_at_the_same_gate() -> None:
    out = _run(
        _args(plan_gate=True, answers=PLAN_ANSWER),
        _responses() | {"interpret-plan-1": [UNCLEAR]},
    )
    ret = out["return"]
    assert (ret["status"], ret["stage"], ret["kind"]) == ("needs_human", "plan", "plan_approval")
    assert "add the thing" in ret["question"] and "could not be classified" in ret["question"]
    assert _labels(out) == ["plan", "interpret-plan-1"]


def test_interpret_null_is_stage_failed_not_a_reask() -> None:
    """A missing result is a failed stage (usage limit, auth, crash): the engine must see it."""
    out = _run(_args(plan_gate=True, answers=PLAN_ANSWER), _responses() | {"interpret-plan-1": []})
    assert (out["return"]["status"], out["return"]["stage"]) == ("stage_failed", "interpret-plan-1")


def test_interpret_reask_replays_k_then_interprets_k_plus_1() -> None:
    two = [*PLAN_ANSWER, {"k": 2, "label": "plan", "mode": "after"}]
    responses = _with_epoch(_responses(), 2, skip=("plan",)) | {
        "interpret-plan-1": [UNCLEAR],
        "interpret-plan-2": [GO2],
    }
    out = _run(_args(plan_gate=True, answers=two), responses)
    assert _labels(out)[:4] == ["plan", "interpret-plan-1", "interpret-plan-2", "setup@a2"]
    assert f"{RUN_DIR}/inputs/answers/2.md" in _call(out, "interpret-plan-2")["prompt"]
    assert out["return"]["status"] == "completed"


def test_interpret_unclear_then_amend_replans() -> None:
    two = [*PLAN_ANSWER, {"k": 2, "label": "plan", "mode": "after"}]
    amend = {"action": "amend", "extra_rounds": 0, "guidance": "smaller"}
    responses = _responses() | {
        "interpret-plan-1": [UNCLEAR],
        "interpret-plan-2": [amend],
        "plan@a2": [PLAN],
    }
    out = _run(_args(plan_gate=True, answers=two), responses)
    assert _labels(out) == ["plan", "interpret-plan-1", "interpret-plan-2", "plan@a2"]
    ret = out["return"]
    assert (ret["status"], ret["stage"]) == ("needs_human", "plan@a2")


def test_interpret_reask_at_a_later_epoch() -> None:
    """A gate reached after an earlier answer (askLabel ``plan@a1``) re-asks under that label."""
    amend = {"action": "amend", "extra_rounds": 0, "guidance": "smaller"}
    answers = [*PLAN_ANSWER, {"k": 2, "label": "plan@a1", "mode": "after"}]
    responses = _responses() | {
        "interpret-plan-1": [amend],
        "plan@a1": [PLAN],
        "interpret-plan@a1-2": [UNCLEAR],
    }
    out = _run(_args(plan_gate=True, answers=answers), responses)
    assert _labels(out) == ["plan", "interpret-plan-1", "plan@a1", "interpret-plan@a1-2"]
    assert (out["return"]["status"], out["return"]["stage"]) == ("needs_human", "plan@a1")
    third = [*answers, {"k": 3, "label": "plan@a1", "mode": "after"}]
    responses |= {"interpret-plan@a1-3": [GO2]}
    responses |= _with_epoch(_responses(), 3, skip=("plan",))
    done = _run(_args(plan_gate=True, answers=third), responses)
    assert "interpret-plan@a1-3" in _labels(done) and done["return"]["status"] == "completed"


def test_interpret_abort_cancels() -> None:
    abort = {"action": "abort", "extra_rounds": 0, "guidance": ""}
    out = _run(
        _args(plan_gate=True, answers=PLAN_ANSWER),
        _responses() | {"interpret-plan-1": [abort]},
    )
    assert (out["return"]["status"], out["return"]["stage"]) == ("cancelled", "interpret-plan-1")


def test_interpret_on_every_gate_kind() -> None:
    """rounds_exhausted and merge_blocked gates take the same path."""
    review = _run(
        _args(limits={"review_rounds": 1, "qa_rounds": 3},
              answers=[{"k": 1, "label": "review-r1", "mode": "after"}]),
        _responses(**{"review-r1-rev-a": [CHANGES]}) | {"interpret-review-r1-1": [UNCLEAR]},
    )  # fmt: skip
    assert (review["return"]["status"], review["return"]["stage"]) == ("needs_human", "review-r1")
    assert review["return"]["kind"] == "rounds_exhausted"
    merge = _run(
        _args(answers=[{"k": 1, "label": "merge", "mode": "after"}]),
        _responses(merge=[BLOCKED]) | {"interpret-merge-1": [UNCLEAR]},
    )
    assert (merge["return"]["status"], merge["return"]["stage"]) == ("needs_human", "merge")
    assert "agentType" not in _call(merge, "interpret-merge-1")["optionKeys"]


# -- verify: the orchestrator-run verify stage of a project declared in projects.yaml ----------
VERIFY_FILE = f"{RUN_DIR}/inputs/verify-command"
EVIDENCE = f"{RUN_DIR}/out/evidence"
SHA = "a" * 40


def _verified(
    code: int = 0, *, name: str = "verify-r1", clean: bool = True, mode: str = "executed"
) -> dict[str, Any]:
    return {
        "head_sha": SHA, "tree_clean": clean, "command": "make check", "command_exit_code": code,
        "log_path": f"{EVIDENCE}/{name}/verify.log", "duration_s": 3, "mode": mode,
        "exit_code": 0,
    }  # fmt: skip


def _declared(**over: Any) -> dict[str, Any]:
    return _args(verify_command=VERIFY_FILE, **over)


def _vresponses(**over: list[Any]) -> dict[str, list[Any]]:
    base = _responses(
        **{"verify-r1": [_verified()], "verify-qa-r1": [_verified(name="verify-qa-r1")]}
    )
    base.update(over)
    return base


TODAY = ["plan", "setup", "implement", "review-r1-rev-a", "qa-r1", "deploy", "merge"]


def test_undeclared_project_runs_no_verify_stage() -> None:
    out = _run(_args(), _vresponses())
    assert _labels(out) == TODAY
    assert out["return"]["status"] == "completed"
    for label in ("review-r1-rev-a", "qa-r1"):
        prompt = _call(out, label)["prompt"]
        assert "Verify evidence" not in prompt and "verify.sh" not in prompt, label
        assert "result.json" not in prompt, label


def test_declared_project_verifies_before_every_review_and_qa_round() -> None:
    out = _run(_declared(), _vresponses())
    assert _labels(out) == [
        "plan", "setup", "implement", "verify-r1", "review-r1-rev-a", "verify-qa-r1", "qa-r1",
        "deploy", "merge",
    ]  # fmt: skip
    assert out["return"]["status"] == "completed"
    _assert_script_stages_role_less(out)
    for label, phase in (("verify-r1", "Review"), ("verify-qa-r1", "QA")):
        call = _call(out, label)
        assert call["phase"] == phase and call["schema"] is not None
        assert "model" not in call["optionKeys"]
        prompt = call["prompt"]
        assert (
            f"bash '{RUN_DIR}/script/stage/verify.sh' '{WORKTREE}' '{VERIFY_FILE}' '{EVIDENCE}' "
            f"'{label}'" in prompt
        )
        assert "600000" in prompt and "makes no decision of its own" in prompt
        assert "add the thing" not in prompt and "Approved plan" not in prompt


def test_verify_runs_on_the_script_model() -> None:
    out = _run(_declared(script_model="haiku"), _vresponses())
    for label in ("verify-r1", "verify-qa-r1"):
        assert _call(out, label)["model"] == "haiku"


def test_verify_schema_requires_mode_so_the_prompt_never_says_undefined() -> None:
    schema = _call(_run(_declared(), _vresponses()), "verify-r1")["schema"]
    assert "mode" in schema["required"]
    jsonschema.validate(_verified(), schema)
    without = {k: v for k, v in _verified().items() if k != "mode"}
    with pytest.raises(jsonschema.ValidationError):
        jsonschema.validate(without, schema)


def test_review_and_qa_prompts_name_the_verify_evidence_of_their_round() -> None:
    plain = _run(_args(), _vresponses())
    out = _run(_declared(), _vresponses())
    review = _call(out, "review-r1-rev-a")["prompt"]
    assert f"{EVIDENCE}/verify-r1/verify.log" in review
    assert f"{EVIDENCE}/verify-r1/result.json" in review and SHA in review
    assert "not evidence" not in review
    note = [s for s in review.split("\n\n") if "Verify evidence" in s]
    assert len(note) == 1  # one added section; the undeclared prompt is the rest, unchanged
    assert review.replace("\n\n" + note[0], "") == _call(plain, "review-r1-rev-a")["prompt"]
    qa = _call(out, "qa-r1")["prompt"]
    assert f"{EVIDENCE}/verify-qa-r1/verify.log" in qa
    assert f"{EVIDENCE}/verify-qa-r1/result.json" in qa
    assert "verification.mode" in qa and "same head" in qa


def test_dirty_tree_verify_log_is_not_evidence_for_the_head() -> None:
    out = _run(_declared(), _vresponses(**{"verify-r1": [_verified(clean=False)]}))
    assert out["return"]["status"] == "completed"  # a dirty tree is not red by itself
    assert "not evidence for head" in _call(out, "review-r1-rev-a")["prompt"]


def test_reused_verify_names_the_log_of_the_run_that_executed() -> None:
    reused = _verified(name="verify-r1", mode="reused")
    out = _run(_declared(), _vresponses(**{"verify-qa-r1": [reused]}))
    qa = _call(out, "qa-r1")["prompt"]
    assert f"{EVIDENCE}/verify-r1/verify.log" in qa  # the log from the result
    assert f"{EVIDENCE}/verify-qa-r1/result.json" in qa  # the result file from the label


@pytest.mark.parametrize("code", [1, 5])
def test_red_verify_skips_the_reviewers_and_goes_to_a_fix_round(code: int) -> None:
    responses = _vresponses(
        **{
            "verify-r1": [_verified(code)], "fix-r1": [FIX],
            "verify-r2": [_verified(name="verify-r2")], "review-r2-rev-a": [APPROVE],
        }
    )  # fmt: skip
    out = _run(_declared(), responses)
    assert _labels(out)[2:7] == ["implement", "verify-r1", "fix-r1", "verify-r2", "review-r2-rev-a"]
    assert "review-r1-rev-a" not in _labels(out)
    fix = _call(out, "fix-r1")
    assert fix["agentType"] == "eng"
    assert f"`make check` exited {code}" in fix["prompt"]
    assert f"{EVIDENCE}/verify-r1/verify.log" in fix["prompt"]
    assert out["return"]["status"] == "completed"


def test_red_verify_uses_the_round_budget_and_ends_in_rounds_exhausted() -> None:
    responses = _vresponses(
        **{
            "verify-r1": [_verified(1)],
            "fix-r1": [FIX],
            "verify-r2": [_verified(2, name="verify-r2")],
        }
    )
    out = _run(_declared(limits={"review_rounds": 2, "qa_rounds": 3}), responses)
    assert _labels(out) == ["plan", "setup", "implement", "verify-r1", "fix-r1", "verify-r2"]
    ret = out["return"]
    assert (ret["status"], ret["kind"], ret["stage"]) == (
        "needs_human", "rounds_exhausted", "review-r2"
    )  # fmt: skip
    assert "`make check` exited 2" in ret["question"]
    assert f"{EVIDENCE}/verify-r2/verify.log" in ret["question"]


def test_rounds_exhausted_continue_after_red_verify_verifies_again() -> None:
    first = _vresponses(**{"verify-r1": [_verified(1)]})
    asked = _run(_declared(limits={"review_rounds": 1, "qa_rounds": 3}), first)
    assert asked["return"]["stage"] == "review-r1"
    answers = [{"k": 1, "label": "review-r1", "mode": "after"}]
    go = {"action": "continue", "extra_rounds": 0, "guidance": ""}
    after = _with_epoch(_vresponses(), 1, skip=("plan", "setup", "implement")) | first
    after["interpret-review-r1-1"] = [go]
    out = _run(_declared(limits={"review_rounds": 1, "qa_rounds": 3}, answers=answers), after)
    assert _labels(out)[3:7] == [
        "verify-r1", "interpret-review-r1-1", "verify-r1@a1", "review-r1-rev-a@a1"
    ]  # fmt: skip
    assert out["return"]["status"] == "completed"
    assert out["calls"][:4] == asked["calls"]


def test_red_verify_in_the_qa_loop_skips_the_qa_agent() -> None:
    responses = _vresponses(
        **{
            "verify-qa-r1": [_verified(1, name="verify-qa-r1")], "qa-fix-r1": [FIX],
            "verify-qa-r2": [_verified(name="verify-qa-r2")], "qa-r2": [GREEN],
        }
    )  # fmt: skip
    out = _run(_declared(), responses)
    assert _labels(out)[4:] == [
        "review-r1-rev-a", "verify-qa-r1", "qa-fix-r1", "verify-qa-r2", "qa-r2", "deploy", "merge",
    ]  # fmt: skip
    assert "qa-r1" not in _labels(out)
    assert f"{EVIDENCE}/verify-qa-r1/verify.log" in _call(out, "qa-fix-r1")["prompt"]
    assert out["return"]["status"] == "completed"


def test_merge_blocked_requalification_verifies_again() -> None:
    go = {"action": "continue", "extra_rounds": 0, "guidance": ""}
    responses = _vresponses(merge=[BLOCKED]) | {
        "interpret-merge-1": [go], "verify-qa-r1@a1": [_verified(name="verify-qa-r1")],
        "qa-r1@a1": [GREEN], "merge@a1": [MERGED],
    }  # fmt: skip
    answers = [{"k": 1, "label": "merge", "mode": "after"}]
    out = _run(_declared(answers=answers), responses)
    assert _labels(out)[-4:] == ["interpret-merge-1", "verify-qa-r1@a1", "qa-r1@a1", "merge@a1"]
    assert out["return"]["status"] == "completed"


def test_reviewer_question_reruns_the_reviewers_not_the_verify_stage() -> None:
    asks = {"needs_human": {"question": "Keep the public name?"}}
    first = _vresponses(**{"review-r1-rev-a": [APPROVE | asks]})
    asked = _run(_declared(), first)
    assert (asked["return"]["status"], asked["return"]["stage"]) == (
        "needs_human",
        "review-r1-rev-a",
    )
    answers = [{"k": 1, "label": "review-r1-rev-a", "mode": "rerun"}]
    after = first | {
        "review-r1-rev-a@a1": [APPROVE], "verify-qa-r1@a1": [_verified(name="verify-qa-r1")],
        "qa-r1@a1": [GREEN], "deploy@a1": [DEPLOYED], "merge@a1": [MERGED],
    }  # fmt: skip
    out = _run(_declared(answers=answers), after)
    assert _labels(out)[3:6] == ["verify-r1", "review-r1-rev-a@a1", "verify-qa-r1@a1"]
    assert out["calls"][3] == asked["calls"][3]
    assert out["return"]["status"] == "completed"


@pytest.mark.parametrize(
    "result",
    [
        {"exit_code": 2, "error": "verify.sh: usage", "head_sha": ""},
        {"head_sha": SHA, "command_exit_code": 0, "log_path": "/x"},  # no exit_code
        {"head_sha": SHA, "log_path": "/x", "exit_code": 0},  # no command_exit_code
        {"head_sha": SHA, "command_exit_code": 0, "log_path": "", "exit_code": 0},
    ],
)
def test_verify_script_failure_is_a_stage_failure(result: dict[str, Any]) -> None:
    out = _run(_declared(), _vresponses(**{"verify-r1": [result]}))
    assert (out["return"]["status"], out["return"]["stage"]) == ("stage_failed", "verify-r1")
    assert "review-r1-rev-a" not in _labels(out)


def test_qa_schema_requires_verification() -> None:
    schema = _call(_run(_args(), _vresponses()), "qa-r1")["schema"]
    assert "verification" in schema["required"]
    sample = GREEN | {"head_sha": SHA}
    without = {k: v for k, v in sample.items() if k != "verification"}
    with pytest.raises(jsonschema.ValidationError):
        jsonschema.validate(without, schema)
    for mode in ("executed", "cached", "reused", "none"):
        jsonschema.validate(sample | {"verification": UNVERIFIED | {"mode": mode}}, schema)
    for bad in (UNVERIFIED | {"mode": "fresh"}, {"mode": "none", "command": ""}):
        with pytest.raises(jsonschema.ValidationError):
            jsonschema.validate(sample | {"verification": bad}, schema)
    qa = _call(_run(_args(), _vresponses()), "qa-r1")["prompt"]
    assert "verification" in qa and "none" in qa


def test_verify_prompts_name_no_runner() -> None:
    out = _run(_declared(), _vresponses())
    for call in out["calls"]:
        low = call["prompt"].lower()
        for name in ("gradle", "pytest", "--rerun-tasks"):
            assert name not in low, (call["label"], name)


# ---------------------------------------------------------------- plan amend (D16)
FIRST_PLAN_PROMPT = Path(__file__).resolve().parents[1] / "fixtures" / "first_plan_prompt.txt"
AMEND = {"action": "amend", "extra_rounds": 0, "guidance": "split the second step"}


def _amend_runs(**over: Any) -> dict[str, dict[str, Any]]:
    """An amend at each of the three gates: plan, rounds_exhausted and merge_blocked."""
    after = _with_epoch(_responses(), 1, skip=("plan",)) | {"plan@a1": [PLAN]}
    plan_gate = _run(
        _args(plan_gate=True, answers=[{"k": 1, "label": "plan", "mode": "after"}], **over),
        _responses() | {"interpret-plan-1": [AMEND], "plan@a1": [PLAN]},
    )
    rounds = _run(
        _args(
            limits={"review_rounds": 1, "qa_rounds": 3},
            answers=[{"k": 1, "label": "review-r1", "mode": "after"}],
            **over,
        ),
        _responses(**{"review-r1-rev-a": [CHANGES]}) | {"interpret-review-r1-1": [AMEND]} | after,
    )
    merge = _run(
        _args(answers=[{"k": 1, "label": "merge", "mode": "after"}], **over),
        _responses(merge=[BLOCKED]) | {"interpret-merge-1": [AMEND]} | after,
    )
    return {"plan": plan_gate, "rounds": rounds, "merge": merge}


def test_first_plan_prompt_is_byte_identical_to_the_original_text() -> None:
    expected = FIRST_PLAN_PROMPT.read_text(encoding="utf-8")
    for over in ({}, {"plan_amend_model": "cheap-model"}, {"plan_gate": True}):
        assert _call(_run(_args(**over), _responses()), "plan")["prompt"] == expected


@pytest.mark.parametrize("gate", ["plan", "rounds", "merge"])
def test_amend_at_every_gate_revises_the_previous_plan(gate: str) -> None:
    out = _amend_runs()[gate]
    prompt = _call(out, "plan@a1")["prompt"]
    low = prompt.lower()
    assert "revise" in low and "re-inspect only" in low
    assert "Write an implementation plan" not in prompt
    assert "Your previous plan was:\n" in prompt and '"add the thing"' in prompt
    assert "split the second step" in prompt
    assert _call(out, "plan")["prompt"] == FIRST_PLAN_PROMPT.read_text(encoding="utf-8")


def test_plan_amend_model_unset_passes_no_model_on_any_plan_round() -> None:
    for gate, out in _amend_runs().items():
        for call in out["calls"]:
            if call["label"].split("@")[0] == "plan":
                assert call["model"] is None, (gate, call["label"])
                assert "model" not in call["optionKeys"], (gate, call["label"])


def test_plan_amend_model_set_only_on_amend_rounds() -> None:
    for gate, out in _amend_runs(plan_amend_model="cheap-model").items():
        first = _call(out, "plan")
        assert first["model"] is None and "model" not in first["optionKeys"], gate
        amended = _call(out, "plan@a1")
        assert amended["model"] == "cheap-model" and "model" in amended["optionKeys"], gate
        others = [c for c in out["calls"] if c["label"].split("@")[0] != "plan"]
        assert all(c["model"] != "cheap-model" for c in others), gate


def _pinned_amend_run(gate: str, **over: Any) -> dict[str, Any]:
    """A pinned-plan run (no first plan) amended at the merge or the rounds_exhausted gate."""
    after = _with_epoch(_responses(), 1, skip=("plan",)) | {"plan@a1": [PLAN]}
    if gate == "merge":
        answers = [{"k": 1, "label": "merge", "mode": "after"}]
        responses = _responses(merge=[BLOCKED]) | {"interpret-merge-1": [AMEND]} | after
        return _run(_args(plan_pinned=True, answers=answers, **over), responses)
    answers = [{"k": 1, "label": "review-r1", "mode": "after"}]
    responses = _responses(**{"review-r1-rev-a": [CHANGES]}) | {"interpret-review-r1-1": [AMEND]}
    limits = {"review_rounds": 1, "qa_rounds": 3}
    return _run(_args(plan_pinned=True, limits=limits, answers=answers, **over), responses | after)


@pytest.mark.parametrize("gate", ["rounds", "merge"])
def test_pinned_plan_replan_keeps_the_revise_plan_json_sentence(gate: str) -> None:
    """With a pinned plan there is no in-run plan to hand over: the existing sentence stays and
    no previous plan is invented."""
    out = _pinned_amend_run(gate)
    assert "plan" not in _labels(out)  # the pinned plan is the first plan
    prompt = _call(out, "plan@a1")["prompt"]
    assert f"A previously approved plan is in {RUN_DIR}/inputs/plan.json; revise it." in prompt
    assert "Your previous plan was" not in prompt
    assert "Write an implementation plan" in prompt


@pytest.mark.parametrize("gate", ["rounds", "merge"])
def test_pinned_plan_replan_takes_the_amend_model_when_set(gate: str) -> None:
    """In a pinned run every plan call is a re-plan: model on it when the setting is set, no
    model option when unset."""
    cheap = _call(_pinned_amend_run(gate, plan_amend_model="cheap-model"), "plan@a1")
    assert cheap["model"] == "cheap-model" and "model" in cheap["optionKeys"]
    plain = _call(_pinned_amend_run(gate), "plan@a1")
    assert plain["model"] is None and "model" not in plain["optionKeys"]


def test_merge_prompt_never_points_at_the_checked_out_log() -> None:
    """The subject comes from the brief and the branch's own commits; conventions from the base
    branch's log, never the repo checkout's HEAD (which may be unrelated work)."""
    merge = _call(_run(_args(), _responses()), "merge")["prompt"]
    assert f"git -C '{WORKTREE}' log 'main..dioxide/feature-t1'" in merge
    assert "git -C '/srv/repos/app' log 'main'" in merge
    assert "git -C '/srv/repos/app' log`" not in merge
    assert f"{RUN_DIR}/inputs/brief.md" in merge
    assert "never copy an existing commit's subject" in merge


def test_given_merge_subject_is_passed_verbatim() -> None:
    given = f"{RUN_DIR}/inputs/merge-subject.txt"
    out = _run(_args(merge_subject_file=given), _responses())
    merge = _call(out, "merge")["prompt"]
    assert f"'squash' 't-1' '{given}' 'given'" in merge
    assert "do not write one" in merge
    assert "out/merge-subject.txt" not in merge
    assert out["return"]["status"] == "completed"


def test_merge_strategy_none_never_merges() -> None:
    out = _run(_args(merge_strategy="none"), _responses())
    assert not any(label.startswith("merge") for label in _labels(out))
    assert not any("merge.sh" in c["prompt"] for c in out["calls"])
    ret = out["return"]
    assert ret["status"] == "completed"
    assert ret["result"]["merged"] is False
    assert ret["result"]["approved_head"] == "h-qa"
    assert ret["result"]["gate"] == "green"
    assert "merge_sha" not in ret["result"]
    assert ret["stage"] == "qa-r1"  # a real step label
    assert "deploy" in _labels(out)  # a planned deploy still runs; only the merge is skipped


def test_merge_rerun_after_a_block_is_told_the_reason() -> None:
    go = {"action": "continue", "extra_rounds": 0, "guidance": ""}
    answers = [{"k": 1, "label": "merge", "mode": "after"}]
    requalified = _responses(merge=[BLOCKED]) | {
        "interpret-merge-1": [go], "qa-r1@a1": [GREEN], "merge@a1": [MERGED],
    }  # fmt: skip
    out = _run(_args(answers=answers), requalified)
    assert BLOCKED["reason"] not in _call(out, "merge")["prompt"]
    assert (
        f"The previous merge attempt was refused: {BLOCKED['reason']}"
        in _call(out, "merge@a1")["prompt"]
    )


def test_stages_that_run_commands_keep_their_logs_in_the_evidence_dir() -> None:
    """The implement and fix stages save the logs QA may need (device or UI flows
    included) under the run's evidence dir, never /tmp; QA is told to look there first."""
    evidence = f"{RUN_DIR}/out/evidence"
    responses = _responses(**{"qa-r1": [RED], "qa-fix-r1": [FIX], "qa-r2": [GREEN]})
    out = _run(_args(), responses)
    for label in ("implement", "qa-fix-r1"):
        prompt = _call(out, label)["prompt"]
        assert f"{evidence}/{label}/" in prompt, label
        assert "/tmp" in prompt, label  # named as the place not to use
    qa = _call(out, "qa-r2")["prompt"]
    assert f"{evidence}/" in qa and "before recording a check as not_run" in qa


# -- test counts reported for one head -----------------------------------------------------------
SUITE = 'pytest -m "not e2e" -q'


def _check(command: str, count: Any, **over: Any) -> dict[str, Any]:
    entry = {"command": command, "result": "pass", "source": "executed", "tests_executed": count}
    return {k: v for k, v in (entry | over).items() if v is not None}


def _counted(reviews: list[list[Any]], qa: list[Any], **args: Any) -> dict[str, Any]:
    """One review round and QA of the head the implementer committed, with these ``checks``."""
    slugs = [f"rev-{i}" for i in range(len(reviews))]
    responses = _responses(
        implement=[{**IMPL, "head_sha": "h-1"}],
        **{f"review-r1-{s}": [{**APPROVE, "checks": c}]
           for s, c in zip(slugs, reviews, strict=True)},
        **{"qa-r1": [{**GREEN, "head_sha": "h-1", "checks": qa}]},
    )  # fmt: skip
    roles = {**_args()["roles"], "reviewers": slugs}
    ret: dict[str, Any] = _run(_args(roles=roles, **args), responses)["return"]
    assert ret["status"] == "completed"
    return ret


@pytest.mark.parametrize("strategy", ["none", "squash"])
def test_differing_test_counts_for_one_head_are_flagged(strategy: str) -> None:
    """The same command written three ways (a venv's python -m, a cd and an env prefix)."""
    ret = _counted(
        [
            [_check(f"/srv/app/.venv/bin/python -m {SUITE}", 4307)],
            [_check(f'cd {WORKTREE} && PYTHONPATH="src lib" python3.12 -m  {SUITE}', 4308)],
        ],
        [_check(SUITE, 4307)],
        merge_strategy=strategy,
    )
    assert ret["result"]["test_count_mismatches"] == [
        {"command": SUITE, "counts": {"review-r1-rev-0": 4307, "review-r1-rev-1": 4308,
                                      "qa-r1": 4307}}
    ]  # fmt: skip
    assert ret["result"]["gate"] == "green"  # a flag for the reader, never a gate


@pytest.mark.parametrize(
    ("reviews", "qa"),
    [
        ([[_check(SUITE, 10)], [_check(SUITE, 10)]], [_check(SUITE, 10)]),
        ([[_check(SUITE, 10)]], [_check("pytest tests/unit -q", 4)]),  # another command
        ([[_check(SUITE, 10)]], [_check(SUITE, None)]),  # no count stated
        ([[_check(SUITE, 9, source="not_verified")]], [_check(SUITE, 10)]),  # an unchecked claim
        ([[_check(SUITE, 0, result="not_run")]], [_check(SUITE, 10)]),
        ([[]], []),
        # two packages of one repository
        ([[_check("api/.venv/bin/pytest -q", 5)]], [_check("worker/.venv/bin/pytest -q", 6)]),
        ([[_check("/srv/a/bin/test", 5)]], [_check("/srv/b/bin/test", 6)]),
        ([[_check("cd api && npm test", 5)]], [_check("cd web && npm test", 6)]),
    ],
)
def test_test_counts_that_agree_or_do_not_compare_are_not_flagged(
    reviews: list[list[Any]], qa: list[Any]
) -> None:
    assert "test_count_mismatches" not in _counted(reviews, qa)["result"]


def test_counts_of_an_earlier_head_are_not_compared() -> None:
    """A fix round adds a test: the count of the head before it is not a mismatch."""
    first = {**CHANGES, "checks": [_check(SUITE, 10)]}
    second = {**APPROVE, "checks": [_check(SUITE, 11)]}
    responses = _responses(
        implement=[{**IMPL, "head_sha": "h-1"}],
        **{
            "review-r1-rev-a": [first], "fix-r1": [{**FIX, "head_sha": "h-2"}],
            "review-r2-rev-a": [second],
            "qa-r1": [{**GREEN, "head_sha": "h-2", "checks": [_check(SUITE, 11)]}],
        },
    )  # fmt: skip
    ret = _run(_args(), responses)["return"]
    assert "test_count_mismatches" not in ret["result"]


def test_counts_after_a_qa_fix_compare_only_the_approved_head() -> None:
    responses = _responses(
        implement=[{**IMPL, "head_sha": "h-1"}],
        **{
            "review-r1-rev-a": [{**APPROVE, "checks": [_check(SUITE, 10)]}],
            "qa-r1": [{**RED, "head_sha": "h-1", "checks": [_check(SUITE, 12)]}],
            "qa-fix-r1": [{**FIX, "head_sha": "h-2"}],
            "qa-r2": [{**GREEN, "head_sha": "h-2", "checks": [_check(SUITE, 13)]}],
        },
    )  # fmt: skip
    ret = _run(_args(), responses)["return"]
    assert "test_count_mismatches" not in ret["result"]
