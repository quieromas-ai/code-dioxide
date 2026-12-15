"""The ``args`` object of the feature-lifecycle Workflow script.

Only small, engine-built values: ids, paths, roles, limits and the ``answers`` metadata. Large or
human-written content (brief, pinned plan, answers) lives in read-only files under the run's
``inputs/`` directory and is referenced by path from the stage prompts.
"""

from typing import Any

from src.config import TASK_MERGE_STRATEGIES, Settings
from src.roles import Roles
from src.tasks import Task


def _required(task: Task, name: str) -> str:
    value = getattr(task, name)
    if not isinstance(value, str) or not value:
        raise ValueError(f"task {task.id} has no {name}")
    return value


def build_lifecycle_args(
    task: Task, settings: Settings, roles: Roles, *, verify_command: str | None
) -> dict[str, Any]:
    """The lifecycle args for ``task``; pure, so equal inputs give byte-identical JSON.

    ``plan_gate`` is ``input_context.plan_gate is True``; ``plan_pinned`` is whether
    ``input_context.approved_plan`` was given (the engine writes it to ``inputs/plan.json``).
    ``answers`` starts empty and only ever grows by appending ``{k, label, mode}``.
    ``script_model`` (the setup, merge and interpret stages' model) is present only when the user
    set it: args frozen before it existed keep running unchanged (those stages on the parent's
    model).
    ``plan_amend_model`` (the plan stage's model on an amend) is present only when the user set
    it, for the same reason.
    ``verify_command`` (the path of the run's ``inputs/verify-command``, given by the caller when
    that file exists) is present only for a project declared in projects.yaml: args frozen
    before it existed, and undeclared projects, run without a verify stage. The command itself
    is never in the args.
    """
    context = task.input_context_dict
    args: dict[str, Any] = {
        "task_id": task.id,
        "run_dir": str(task.run_dir),
        "repo": _required(task, "cwd"),
        "base_branch": _required(task, "base_branch"),
        "branch": _required(task, "branch"),
        "worktree": _required(task, "worktree"),
        "roles": {
            "planner": roles.planner,
            "implementer": roles.implementer,
            "reviewers": list(roles.reviewers),
            "qa": roles.qa,
            "deployer": roles.deployer,
        },
        "limits": {"review_rounds": settings.review_rounds, "qa_rounds": settings.qa_rounds},
        "merge_strategy": _merge_strategy(context, settings),
        "plan_gate": context.get("plan_gate") is True,
        "plan_pinned": context.get("approved_plan") is not None,
        "answers": [],
    }
    if settings.script_model is not None:
        args["script_model"] = settings.script_model
    if settings.plan_amend_model is not None:
        args["plan_amend_model"] = settings.plan_amend_model
    if verify_command is not None:
        args["verify_command"] = verify_command
    subject_file = task.run_dir / "inputs" / "merge-subject.txt"
    if isinstance(context.get("merge_subject"), str) and subject_file.is_file():
        args["merge_subject_file"] = str(subject_file)
    return args


def _merge_strategy(context: dict[str, Any], settings: Settings) -> str:
    """The task's own strategy when valid (submit validates it; a task queued by an older
    version was not), else the setting."""
    given = context.get("merge_strategy")
    return given if given in TASK_MERGE_STRATEGIES else settings.merge_strategy
