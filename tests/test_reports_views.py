import json
from pathlib import Path
from typing import Any

from src.auth import Access
from src.reports.views import LIST_ROW_KEYS, STATUS_KEYS, STEP_KEYS
from tests.helpers import Env
from tests.reports_fixture import client_as, insert_attempt, insert_step, insert_task

SECRET = "PLANTED-SECRET-XYZ"


async def plant(task_id: str = "t1") -> str:
    output = {"text": SECRET, "return": {"x": SECRET}, "tokens_used": 5, "cost_usd": 0.1}
    await insert_task(
        task_id, kind="lifecycle", description=f"Headline\n{SECRET}", error=SECRET,
        status="needs_human",
        output_json=json.dumps(output), question_json=json.dumps({"q": SECRET}),
        branch=SECRET, worktree=f"/w/{SECRET}", created_at=1.0,
    )  # fmt: skip
    await insert_step(task_id, "plan", phase="Plan", git_branch=SECRET, git_head="abc")
    await insert_attempt(task_id, 1, ended_at=2.0, cost_usd=0.1, reason="clean_exit")
    return task_id


async def test_reports_scope_strips_free_text(env: Env) -> None:
    task_id = await plant()
    async with client_as(env, Access.reports) as client:
        for path in ("/api/v1/tasks", f"/api/v1/tasks/{task_id}"):
            response = await client.get(path)
            assert response.status_code == 200, path
            assert SECRET not in response.text, path
        listed = (await client.get("/api/v1/tasks")).json()
        status = (await client.get(f"/api/v1/tasks/{task_id}")).json()
    assert set(listed) == {"tasks", "count", "next_cursor"}
    (row,) = listed["tasks"]
    assert set(row) <= set(LIST_ROW_KEYS) and row["cost_usd"] == 0.1
    # the first line is the title; the rest of the description and the error stay out
    assert row["title"] == status["title"] == "Headline"
    assert row["error_summary"] is None and status["error_summary"] is None
    assert set(status) <= set(STATUS_KEYS)
    assert status["output"] == {"tokens_used": 5, "cost_usd": 0.1}
    assert status["status"] == "needs_human" and status["cost_complete"] is True
    (step,) = status["steps"]
    assert set(step) <= set(STEP_KEYS) and step["label"] == "plan"


async def test_admin_and_content_see_unchanged_task_routes(env: Env) -> None:
    task_id = await plant()
    expected: dict[str, Any] = {
        "/api/v1/tasks": await env.engine.list(None, None, 20, None),
        f"/api/v1/tasks/{task_id}": await env.engine.status(task_id),
    }
    for access in (Access.admin, Access.content):
        async with client_as(env, access) as client:
            for path, payload in expected.items():
                body = (await client.get(path)).json()
                assert body == json.loads(json.dumps(payload)), (access, path)
                assert SECRET in json.dumps(body)


async def test_reports_scope_shows_kind_agent_and_title_derived_branch(env: Env) -> None:
    """kind and agent are listed; the branch only when it is the template over the description's
    first line (the title), never a branch carrying more of the description."""
    roles = env.engine.roles
    assert roles is not None
    good = roles.branch_name("Fix the widget\nmore detail", "t-good-0001")
    await insert_task(
        "t-good-0001", kind="lifecycle", description="Fix the widget\nmore detail", branch=good,
        status="completed", created_at=1.0,
    )  # fmt: skip
    await plant("t2")
    async with client_as(env, Access.reports) as client:
        shown = (await client.get("/api/v1/tasks/t-good-0001")).json()
        hidden = (await client.get("/api/v1/tasks/t2")).json()
    assert (shown["kind"], shown["branch"]) == ("lifecycle", good)
    assert shown["agent"] is not None
    assert "branch_from_title" not in shown
    assert hidden["branch"] is None and hidden["kind"] == "lifecycle"


async def test_reports_scope_hides_branch_beyond_the_title(env: Env) -> None:
    """The branch is hidden unless it is the slug of the shown title's text as is: not when it
    carries a description line an explicit title replaced, nor a line the redactor or the home
    mapping changes."""
    roles = env.engine.roles
    assert roles is not None
    home = str(Path.home())
    cases = {
        "t-title-0001": ("Patch the payroll export\nmore", "Customer fix"),  # slug of description
        "t-home-00001": (f"Fix {home}/app crash", None),
        "t-redact-001": ("Rotate password=hunter2-example now", None),
        "t-pastcap-01": ("日" * 90 + " acquire the target q3", None),  # slug past the title cap
        "t-cutslug-01": ("!" * 75 + " payroll export", None),  # slug words cut by the cap
    }
    for task_id, (description, title) in cases.items():
        await insert_task(
            task_id, kind="lifecycle", description=description, title=title,
            branch=roles.branch_name(description, task_id), status="completed", created_at=1.0,
        )  # fmt: skip
    async with client_as(env, Access.reports) as client:
        for task_id in cases:
            body = (await client.get(f"/api/v1/tasks/{task_id}")).json()
            assert body["branch"] is None, task_id


async def test_reports_scope_shows_a_branch_named_after_the_given_title(env: Env) -> None:
    roles = env.engine.roles
    assert roles is not None
    branch = roles.branch_name("Customer fix", "t-named-0001")
    await insert_task(
        "t-named-0001", kind="lifecycle", description="Patch the payroll export", branch=branch,
        title="Customer fix", status="completed", created_at=1.0,
    )  # fmt: skip
    async with client_as(env, Access.reports) as client:
        body = (await client.get("/api/v1/tasks/t-named-0001")).json()
    assert body["branch"] == branch and "customer-fix" in branch


async def test_reports_scope_shows_a_branch_of_a_title_at_the_cap(env: Env) -> None:
    roles = env.engine.roles
    assert roles is not None
    for task_id, description in (("t-cap80-0001", "x" * 80), ("t-cap81-0001", "x" * 81)):
        await insert_task(
            task_id, kind="lifecycle", description=description, status="completed",
            branch=roles.branch_name(description, task_id), created_at=1.0,
        )  # fmt: skip
    async with client_as(env, Access.reports) as client:
        for task_id in ("t-cap80-0001", "t-cap81-0001"):
            body = (await client.get(f"/api/v1/tasks/{task_id}")).json()
            assert body["branch"] is not None, task_id


async def test_reports_scope_shows_the_branch_of_a_title_cut_at_the_cap(env: Env) -> None:
    """A title past the cap is shown cut with "…"; the branch slug (40 characters) of the
    full title equals the slug of the shown part, so it shows nothing the title does not."""
    roles = env.engine.roles
    assert roles is not None
    title = (
        "Acme APP-20 / ticket 1108 / TD-32: lifecycle, E7 completion window on "
        "PATCH /progress and the mobile read-only view"
    )
    branch = roles.branch_name(title, "t-long-00001")
    await insert_task(
        "t-long-00001", kind="lifecycle", description="Brief", title=title, branch=branch,
        status="completed", created_at=1.0,
    )  # fmt: skip
    async with client_as(env, Access.reports) as client:
        body = (await client.get("/api/v1/tasks/t-long-00001")).json()
    assert body["title"].endswith("…") and len(body["title"]) == 80
    assert body["branch"] == branch


async def test_reports_scope_still_shows_a_branch_cut_mid_word(env: Env) -> None:
    """Branches named before slugs were cut at a word's end: still a slug of the title."""
    title = "Acme widget export rework with colours and rounding"
    branch = "dioxide/acme-widget-export-rework-with-colours-a-t-old-00"
    for task_id, stored in (("t-old-00001", branch), ("t-old-00002", branch[:-2] + "xx")):
        await insert_task(
            task_id, kind="lifecycle", description="Brief", title=title, branch=stored,
            status="completed", created_at=1.0,
        )  # fmt: skip
    async with client_as(env, Access.reports) as client:
        shown = (await client.get("/api/v1/tasks/t-old-00001")).json()
        other = (await client.get("/api/v1/tasks/t-old-00002")).json()
    assert shown["branch"] == branch and other["branch"] is None


async def test_reports_scope_lists_the_lifecycle_result(env: Env) -> None:
    """A finished lifecycle's result (ids, enums, shas) reaches reports scope; its free
    text does not, and the branch in it follows the task's branch rule."""
    roles = env.engine.roles
    assert roles is not None
    branch = roles.branch_name("Fix the widget", "t-res-00001")
    value = {
        "status": "completed", "stage": "merge",
        "result": {
            "branch": branch, "gate": "green", "review": "approve", "merge_sha": "a1" * 20,
            "merged": False, "approved_head": "b2" * 20, "pr_url": f"https://x/{SECRET}",
            "note": SECRET,
        },
    }  # fmt: skip
    output = {"text": SECRET, "return": value, "tokens_used": 7, "cost_usd": 0.5}
    await insert_task(
        "t-res-00001", kind="lifecycle", description="Fix the widget", branch=branch,
        status="completed", output_json=json.dumps(output), created_at=1.0,
    )  # fmt: skip
    hidden = {**value, "result": {**value["result"], "branch": SECRET}}
    await insert_task(
        "t-res-00002", kind="lifecycle", description="Other", branch=SECRET, status="completed",
        output_json=json.dumps({**output, "return": hidden}), created_at=1.0,
    )  # fmt: skip
    async with client_as(env, Access.reports) as client:
        shown = (await client.get("/api/v1/tasks/t-res-00001")).json()
        other = (await client.get("/api/v1/tasks/t-res-00002")).json()
    assert SECRET not in json.dumps(shown) and SECRET not in json.dumps(other)
    assert shown["output"] == {
        "tokens_used": 7, "cost_usd": 0.5,
        "result": {
            "status": "completed", "stage": "merge", "branch": branch, "gate": "green",
            "review": "approve", "merge_sha": "a1" * 20, "merged": False,
            "approved_head": "b2" * 20,
        },
    }  # fmt: skip
    assert other["output"]["result"]["branch"] is None


async def test_reports_scope_drops_result_values_of_the_wrong_shape(env: Env) -> None:
    """A stage agent relays the result: a value that is not a sha, a known enum or a boolean
    never reaches reports scope."""
    value = {
        "status": "completed", "stage": f"merge {SECRET}",
        "result": {"gate": SECRET, "review": "approve", "merge_sha": SECRET, "merged": "yes",
                   "approved_head": "B2" * 20},
    }  # fmt: skip
    output = {"text": "", "return": value, "tokens_used": 1, "cost_usd": 0.1}
    await insert_task(
        "t-bad-00001", kind="lifecycle", description="Fix", status="completed",
        output_json=json.dumps(output), created_at=1.0,
    )  # fmt: skip
    async with client_as(env, Access.reports) as client:
        body = (await client.get("/api/v1/tasks/t-bad-00001")).json()
    assert body["output"]["result"] == {"status": "completed", "review": "approve"}
