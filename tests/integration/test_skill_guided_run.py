"""Real Runner, SQLite and independent Acceptance behind digest approval."""

from dataclasses import asdict
import hashlib
import json
from pathlib import Path
import shutil
import sqlite3

import pytest

from axis_evo.hashing import canonical_json_bytes
from axis_evo.inspector import inspect_run
from axis_evo.models import PlanStep
from axis_evo.planning_adapter import PlanningResponse, StaticPlanningAdapter, PlanningTransportError
from axis_evo.planning_provenance import initialize_skill_planning_schema, inspect_planning_provenance
from axis_evo.plugins import PluginRegistry
from axis_evo.runner import run_task
from axis_evo.skill_binding import initialize_skill_binding_schema, inspect_skill_trace
from axis_evo.skill_manager import SkillManager
from axis_evo.skill_planner import generate_skill_plan, execute_approved_skill_plan
from axis_evo.skill_storage import initialize_skill_schema
from axis_evo.task_spec import load_task_spec
from axis_evo.tools import PatchFileTool, WriteFileTool, ReadFileTool, RunTestsTool


PLAN = {"schema_version": 1, "steps": [{"step_id": "patch", "tool_name": "patch_file",
    "arguments": {"path": "config.json", "old": '"timeout": 10', "new": '"timeout": 20'}}]}


@pytest.fixture
def context(database, tmp_path):
    initialize_skill_schema(database)
    initialize_skill_binding_schema(database)
    initialize_skill_planning_schema(database)
    assets = tmp_path / "assets"
    shutil.copytree(Path(__file__).resolve().parents[1] / "fixtures/tasks/demo_runner", assets)
    task = assets / "task.json"
    value = json.loads(task.read_text(encoding="utf-8"))
    value["acceptance"]["pytest"]["enabled"] = False
    task.write_text(json.dumps(value), encoding="utf-8")
    manager = SkillManager(database)
    card = manager.create_version("guided.patch", name="Patch timeout", description="",
        instructions="Patch timeout from 10 to 20 exactly once; final Acceptance determines completion.",
        allowed_tools=["patch_file", "write_file", "read_file", "run_tests"])
    manager.promote(card.skill_id, 1, "SHADOW")
    manager.promote(card.skill_id, 1, "TRUSTED")
    registry = PluginRegistry()
    for tool in (PatchFileTool(), WriteFileTool(), ReadFileTool(), RunTestsTool()):
        registry.register(tool)
    return database, task, card, registry, tmp_path / "workspace"


def _generate(context, plan=PLAN):
    connection, task, card, registry, _ = context
    return generate_skill_plan(connection, task, card.ref, registry, StaticPlanningAdapter(json.dumps(plan)))


def _execute(context, proposal, digest=None):
    connection, task, _, registry, workspace = context
    return execute_approved_skill_plan(connection, proposal.proposal_id,
        proposal.plan_sha256 if digest is None else digest, task, workspace, registry)


def _counts(connection):
    return tuple(connection.execute(f"SELECT COUNT(*) FROM {table}").fetchone()[0]
        for table in ("runs", "events", "skill_invocation_bindings", "plan_run_links"))


def test_real_skill_guided_end_to_end_exact_request_approval_binding_and_acceptance(context, monkeypatch):
    connection, task, card, registry, workspace = context
    captured = []
    class Adapter:
        adapter_name = "end_to_end_spy"
        model_id = "deterministic_double"
        def plan(self, request_json):
            request = json.loads(request_json)
            assert request["skill_ref"] == card.ref.to_dict()
            assert request["skill_card"]["instructions"] == card.instructions
            assert request["card_sha256"] == hashlib.sha256(card.canonical_bytes()).hexdigest()
            assert request["skill_card"]["allowed_tools"] == list(card.allowed_tools)
            assert request["task_spec"] == asdict(load_task_spec(task))
            assert request["tool_catalog"]["patch_file"]["required"] == ["path", "old", "new"]
            captured.append(request_json)
            return PlanningResponse(json.dumps(PLAN, indent=2), self.adapter_name, self.model_id)
    proposal = generate_skill_plan(connection, task, card.ref, registry, Adapter())
    assert _counts(connection) == (0, 0, 0, 0) and not workspace.exists()
    assert proposal.request_json == captured[0]
    original = PatchFileTool.execute
    calls = []
    path = connection.execute("PRAGMA database_list").fetchone()[2]
    def committed(tool, sandbox, arguments):
        assert not connection.in_transaction
        other = sqlite3.connect(path, isolation_level=None)
        other.row_factory = sqlite3.Row
        try:
            link = other.execute("SELECT * FROM plan_run_links").fetchone()
            binding = other.execute("SELECT * FROM skill_invocation_bindings").fetchone()
            intent = other.execute("SELECT * FROM events WHERE event_type='TOOL_INTENT'").fetchone()
            assert link["proposal_id"] == proposal.proposal_id
            assert link["approved_plan_sha256"] == proposal.plan_sha256
            assert binding["skill_id"] == card.skill_id and binding["skill_version"] == 1
            assert binding["card_sha256"] == proposal.card_sha256
            assert json.loads(intent["payload_json"])["arguments"] == arguments == proposal.plan[0].arguments
            other.execute("BEGIN IMMEDIATE")
            other.rollback()
        finally:
            other.close()
        calls.append(True)
        return original(tool, sandbox, arguments)
    monkeypatch.setattr(PatchFileTool, "execute", committed)
    run = _execute(context, proposal)
    assert run.status == "COMPLETED" and len(calls) == 1
    assert (workspace / "config.json").read_bytes() == b'{"timeout": 20}\n'
    assert (task.parent / "seed/config.json").read_bytes() == b'{"timeout": 10}\n'
    events = list(connection.execute("SELECT * FROM events WHERE run_id=? ORDER BY seq", (run.run_id,)))
    assert [e["event_type"] for e in events] == ["RUN_STARTED", "TASK_LOADED", "STEP_PLANNED",
        "FILE_OBSERVED", "TOOL_INTENT", "FILE_OBSERVED", "TOOL_RESULT", "STEP_CONFIRMED",
        "VALIDATION_STARTED", "FILE_OBSERVED", "VALIDATION_PASSED", "RUN_COMPLETED"]
    report = inspect_planning_provenance(connection, run.run_id)
    assert report["consistent"]
    assert report["proposal"]["plan_approved"] and report["proposal"]["run_linked"]
    assert report["proposal"]["verified_skill_ref"] == card.ref.to_dict()
    assert report["steps"][0]["step_planned_seq"] == 3
    assert report["steps"][0]["tool_intent_seq"] == 5
    assert report["steps"][0]["tool_result_seq"] == 7
    assert inspect_skill_trace(connection, run.run_id)["consistent"]
    assert inspect_run(connection, run.run_id)["trace"]["consistent"]
    assert run.task_spec_sha256 == proposal.task_spec_sha256
    assert proposal.plan_sha256 == hashlib.sha256(proposal.plan_json.encode()).hexdigest()


@pytest.mark.parametrize("kind", ["missing", "wrong", "uppercase", "other_plan"])
def test_exact_explicit_approval_is_required_before_workspace_or_run(context, kind):
    connection, task, _, registry, workspace = context
    proposal = _generate(context)
    digest = {"missing": None, "wrong": "0" * 64, "uppercase": proposal.plan_sha256.upper()}.get(kind)
    if kind == "other_plan":
        other = json.loads(json.dumps(PLAN))
        other["steps"][0]["arguments"]["new"] = '"timeout": 30'
        digest = _generate(context, other).plan_sha256
    with pytest.raises(ValueError, match="approval|digest"):
        execute_approved_skill_plan(connection, proposal.proposal_id, digest, task, workspace, registry)
    assert _counts(connection) == (0, 0, 0, 0) and not workspace.exists()


def test_caller_cannot_replace_approved_plan_through_runner(context):
    connection, task, card, registry, workspace = context
    proposal = _generate(context)
    altered = proposal.plan
    altered[0].arguments["new"] = '"timeout": 999'
    with pytest.raises(ValueError, match="differs"):
        run_task(connection, task, workspace, altered, registry, skill_ref=card.ref,
            plan_proposal_id=proposal.proposal_id, approved_plan_sha256=proposal.plan_sha256)
    assert _counts(connection) == (0, 0, 0, 0) and not workspace.exists()
    # Mutating the fresh in-memory view cannot affect reloading the stored Plan.
    assert _execute(context, proposal).status == "COMPLETED"
    assert (workspace / "config.json").read_bytes() == b'{"timeout": 20}\n'


@pytest.mark.parametrize("change", ["goal", "acceptance", "different_file"])
def test_taskspec_must_match_canonical_proposal_digest(context, change):
    connection, task, _, registry, workspace = context
    proposal = _generate(context)
    value = json.loads(task.read_text())
    if change == "goal":
        value["goal"] = "Replace the task after planning"
    elif change == "acceptance":
        value["acceptance"]["file_assertions"][0]["expected"] = "different"
    else:
        task = task.parent / "other.json"
        value["task_id"] = "different_task"
    task.write_text(json.dumps(value), encoding="utf-8")
    with pytest.raises(ValueError, match="TaskSpec"):
        execute_approved_skill_plan(connection, proposal.proposal_id, proposal.plan_sha256, task, workspace, registry)
    assert _counts(connection) == (0, 0, 0, 0) and not workspace.exists()


def test_taskspec_formatting_change_preserves_canonical_identity(context):
    _, task, _, _, _ = context
    proposal = _generate(context)
    value = json.loads(task.read_text())
    task.write_text(json.dumps(value, indent=4, sort_keys=True), encoding="utf-8")
    assert _execute(context, proposal).status == "COMPLETED"


@pytest.mark.parametrize("failure", ["first_tool", "validation", "success"])
def test_multi_step_provenance_describes_legal_planned_prefixes(context, failure):
    connection, _, _, _, workspace = context
    plan = json.loads(json.dumps(PLAN))
    if failure == "first_tool":
        plan["steps"][0]["arguments"]["old"] = "literal not found"
    elif failure == "validation":
        plan["steps"][0]["arguments"]["new"] = '"timeout": 30'
    plan["steps"].append({"step_id": "read", "tool_name": "read_file", "arguments": {"path": "config.json"}})
    proposal = _generate(context, plan)
    run = _execute(context, proposal)
    assert run.status == ("COMPLETED" if failure == "success" else "FAILED")
    report = inspect_planning_provenance(connection, run.run_id)
    assert report["consistent"] and len(report["steps"]) == 2
    assert report["steps"][0]["tool_result_seq"] is not None
    if failure == "first_tool":
        assert report["steps"][1]["tool_call_id"] is None
        assert not report["steps"][1]["binding_persisted"]
        confirmed = connection.execute("SELECT payload_json FROM events WHERE event_type='STEP_CONFIRMED'").fetchone()[0]
        assert json.loads(confirmed)["tool_status"] == "FAILED"
    else:
        assert report["steps"][1]["tool_result_seq"] is not None
    assert workspace.exists()


@pytest.mark.parametrize("with_skill", [False, True])
def test_legacy_and_explicit_skill_runner_need_no_migration_004(database, tmp_path, with_skill):
    task = Path(__file__).resolve().parents[1] / "fixtures/tasks/demo_runner/task.json"
    registry = PluginRegistry()
    registry.register(PatchFileTool())
    ref = None
    if with_skill:
        initialize_skill_schema(database)
        initialize_skill_binding_schema(database)
        manager = SkillManager(database)
        card = manager.create_version("legacy", name="Legacy", description="", instructions="Patch", allowed_tools=["patch_file"])
        manager.promote("legacy", 1, "SHADOW")
        manager.promote("legacy", 1, "TRUSTED")
        ref = card.ref
    plan = [PlanStep(**PLAN["steps"][0])]
    run = run_task(database, task, tmp_path / "legacy", plan, registry, skill_ref=ref)
    assert run.status == "COMPLETED"
    assert not database.execute("SELECT 1 FROM sqlite_master WHERE name='plan_proposals'").fetchall()
    assert inspect_planning_provenance(database, run.run_id)["mode"] == "LEGACY_UNPLANNED"


@pytest.mark.parametrize("category", ["timeout", "connection", "http", "transport_json", "assistant_content", "oversized_response"])
def test_provider_failure_isolated_from_task_execution_and_skill_state(context, category):
    connection, task, card, registry, workspace = context
    before = tuple(tuple(row) for row in connection.execute("SELECT * FROM skill_state_events"))
    class Failure:
        adapter_name = "offline_failure"
        model_id = "offline"
        def plan(self, request):
            raise PlanningTransportError(category, 401 if category == "http" else None)
    with pytest.raises(PlanningTransportError) as caught:
        generate_skill_plan(connection, task, card.ref, registry, Failure())
    assert caught.value.category == category
    assert _counts(connection) == (0, 0, 0, 0) and not workspace.exists()
    assert connection.execute("SELECT COUNT(*) FROM plan_proposals").fetchone()[0] == 0
    assert tuple(tuple(row) for row in connection.execute("SELECT * FROM skill_state_events")) == before
