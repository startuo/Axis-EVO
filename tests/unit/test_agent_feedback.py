"""Feedback is derived from real committed Runner facts, never model narrative."""

from copy import deepcopy
from dataclasses import replace
import hashlib
import json
from pathlib import Path
import shutil

import pytest

from axis_evo.agent_feedback import (
    AgentIntegrityError, AgentUnknownOutcome, extract_verified_feedback,
    validate_feedback_context,
)
from axis_evo.hashing import canonical_json_bytes
from axis_evo.inspector import inspect_run
from axis_evo.planning_adapter import StaticPlanningAdapter
from axis_evo.planning_provenance import initialize_skill_planning_schema
from axis_evo.plugins import PluginRegistry
from axis_evo.skill_binding import initialize_skill_binding_schema
from axis_evo.skill_manager import SkillManager
from axis_evo.skill_planner import execute_approved_skill_plan, generate_skill_plan
from axis_evo.skill_storage import initialize_skill_schema
from axis_evo.tools import PatchFileTool, ReadFileTool


@pytest.fixture
def feedback_context(database, tmp_path):
    initialize_skill_schema(database)
    initialize_skill_binding_schema(database)
    initialize_skill_planning_schema(database)
    assets = tmp_path / "assets"
    shutil.copytree(Path(__file__).parents[1] / "fixtures/tasks/demo_runner", assets)
    task = assets / "task.json"
    value = json.loads(task.read_text(encoding="utf-8"))
    value["acceptance"]["pytest"]["enabled"] = False
    task.write_text(json.dumps(value), encoding="utf-8")
    manager = SkillManager(database)
    card = manager.create_version("agent.feedback", name="Controlled configuration edit", description="",
        instructions="Change timeout exactly. Acceptance independently checks the result.",
        allowed_tools=["patch_file", "read_file"])
    manager.promote(card.skill_id, 1, "SHADOW")
    manager.promote(card.skill_id, 1, "TRUSTED")
    registry = PluginRegistry()
    registry.register(PatchFileTool())
    registry.register(ReadFileTool())
    return database, task, card, registry, tmp_path / "workspaces"


def _plan(timeout=15, old='"timeout": 10'):
    return {"schema_version": 1, "steps": [{"step_id": "patch", "tool_name": "patch_file",
        "arguments": {"path": "config.json", "old": old, "new": f'"timeout": {timeout}'}}]}


def _run(context, plan=None, name="attempt"):
    connection, task, card, registry, root = context
    root.mkdir(exist_ok=True)
    proposal = generate_skill_plan(connection, task, card.ref, registry,
        StaticPlanningAdapter(json.dumps(_plan() if plan is None else plan)))
    run = execute_approved_skill_plan(connection, proposal.proposal_id, proposal.plan_sha256,
        task, root / name, registry)
    return proposal, run


def _event(connection, run_id, kind):
    return connection.execute("SELECT * FROM events WHERE run_id=? AND event_type=? ORDER BY seq",
                              (run_id, kind)).fetchone()


def _payload_update(connection, event, **changes):
    payload = json.loads(event["payload_json"])
    payload.update(changes)
    connection.execute("UPDATE events SET payload_json=? WHERE event_id=?",
        (canonical_json_bytes(payload).decode(), event["event_id"]))


def _remove_event(connection, event):
    connection.execute("DELETE FROM events WHERE event_id=?", (event["event_id"],))
    for row in connection.execute("SELECT event_id,seq FROM events WHERE run_id=? AND seq>? ORDER BY seq",
                                  (event["run_id"], event["seq"])).fetchall():
        connection.execute("UPDATE events SET seq=? WHERE event_id=?", (row["seq"] - 1, row["event_id"]))


def _offline_rewrite(connection, table, assignment, parameters):
    """Simulate offline fact corruption, restoring the original immutable guards."""
    guards = connection.execute("SELECT name,sql FROM sqlite_master WHERE type='trigger' AND tbl_name=? "
                                "AND sql LIKE '%BEFORE UPDATE%'", (table,)).fetchall()
    assert guards
    for row in guards:
        connection.execute(f'DROP TRIGGER "{row["name"]}"')
    try:
        connection.execute(f"UPDATE {table} SET {assignment}", parameters)
    finally:
        for row in guards:
            connection.execute(row["sql"])


def _context(feedback=None):
    return {"schema_version": 1, "episode_id": "episode_feedback", "attempt_no": 1 if feedback is None else 2,
            "previous_run_id": None if feedback is None else feedback["previous_run_id"],
            "prior_evidence": feedback}


def test_terminal_validation_failure_has_complete_factual_feedback(feedback_context):
    connection, *_ = feedback_context
    proposal, run = _run(feedback_context)
    feedback = extract_verified_feedback(connection, run.run_id)
    assert feedback["schema_version"] == 1
    assert feedback["previous_run_id"] == run.run_id
    assert feedback["previous_proposal_id"] == proposal.proposal_id
    assert feedback["previous_plan_sha256"] == proposal.plan_sha256
    assert feedback["run_status"] == "FAILED"
    assert feedback["evidence_complete"] is True
    assert feedback["failure_kind"] == "VALIDATION_FAILED"
    assert [item["status"] for item in feedback["tool_results"]] == ["SUCCESS"]
    assert feedback["validation"]["passed"] is False
    terminal = _event(connection, run.run_id, "RUN_FAILED")
    assert feedback["terminal_event_id"] == terminal["event_id"]
    assert feedback["terminal_seq"] == terminal["seq"]
    assert "SKILL_FAULT" not in json.dumps(feedback)


def test_normal_tool_failure_is_feedback_not_skill_attribution(feedback_context):
    connection, *_ = feedback_context
    _, run = _run(feedback_context, _plan(old="never present"))
    feedback = extract_verified_feedback(connection, run.run_id)
    assert feedback["failure_kind"] == "TOOL_REPORTED_FAILURE"
    assert feedback["tool_results"][0]["status"] == "FAILED"
    assert feedback["validation"] is None
    assert feedback["evidence_complete"] is True


def test_completed_run_feedback_preserves_independent_acceptance(feedback_context):
    connection, *_ = feedback_context
    _, run = _run(feedback_context, _plan(20))
    feedback = extract_verified_feedback(connection, run.run_id)
    assert feedback["run_status"] == "COMPLETED"
    assert feedback["failure_kind"] is None
    assert feedback["validation"]["passed"] is True


def test_multi_step_feedback_uses_committed_seq_order(feedback_context):
    connection, *_ = feedback_context
    plan = _plan()
    plan["steps"].insert(0, {"step_id": "z_first", "tool_name": "read_file", "arguments": {"path": "config.json"}})
    plan["steps"].append({"step_id": "a_last", "tool_name": "read_file", "arguments": {"path": "config.json"}})
    _, run = _run(feedback_context, plan)
    feedback = extract_verified_feedback(connection, run.run_id)
    results = feedback["tool_results"]
    assert [item["step_id"] for item in results] == ["z_first", "patch", "a_last"]
    assert [item["seq"] for item in results] == sorted(item["seq"] for item in results)
    actual = connection.execute("SELECT event_id,seq,tool_call_id FROM events WHERE run_id=? "
        "AND event_type='TOOL_RESULT' ORDER BY seq", (run.run_id,)).fetchall()
    assert [(item["event_id"], item["seq"], item["tool_call_id"]) for item in results] == [tuple(row) for row in actual]


def test_feedback_default_omits_raw_output_and_messages(feedback_context, monkeypatch):
    connection, *_ = feedback_context
    original = PatchFileTool.execute
    secret = "UNTRUSTED_PRIVATE_TEST_OUTPUT_DO_NOT_INCLUDE"
    def execute(tool, sandbox, arguments):
        result = original(tool, sandbox, arguments)
        return replace(result, message=secret, result={"stdout": secret, "Authorization": secret})
    monkeypatch.setattr(PatchFileTool, "execute", execute)
    _, run = _run(feedback_context)
    feedback = extract_verified_feedback(connection, run.run_id)
    assert secret not in json.dumps(feedback)
    result = feedback["tool_results"][0]
    assert result["message_excerpt"] is None
    assert result["message_sha256"] == hashlib.sha256(secret.encode()).hexdigest()
    assert result["message_size_bytes"] == len(secret.encode())


def test_opted_in_message_excerpt_is_utf8_bounded_and_hashes_full_evidence(feedback_context, monkeypatch):
    connection, *_ = feedback_context
    original = PatchFileTool.execute
    text = "不可信工具文本" * 1500
    def execute(tool, sandbox, arguments):
        return replace(original(tool, sandbox, arguments), message=text)
    monkeypatch.setattr(PatchFileTool, "execute", execute)
    _, run = _run(feedback_context)
    feedback = extract_verified_feedback(connection, run.run_id, include_message_excerpts=True)
    result = feedback["tool_results"][0]
    assert type(result["message_excerpt"]) is str
    assert len(result["message_excerpt"].encode("utf-8")) <= 2048
    assert text.startswith(result["message_excerpt"])
    assert result["message_excerpt_is_truncated"] is True
    assert result["message_sha256"] == hashlib.sha256(text.encode()).hexdigest()
    assert result["message_size_bytes"] == len(text.encode())
    assert len(canonical_json_bytes(feedback)) <= 16 * 1024


def test_feedback_evidence_hash_is_exact_canonical_fact_snapshot(feedback_context):
    from axis_evo.agent_feedback import _evidence
    connection, *_ = feedback_context
    _, run = _run(feedback_context)
    feedback = extract_verified_feedback(connection, run.run_id)
    assert feedback["evidence_sha256"] == hashlib.sha256(canonical_json_bytes(_evidence(connection, run.run_id))).hexdigest()


def test_unfinished_intent_is_unknown_and_cannot_be_fabricated_as_failure(feedback_context, monkeypatch):
    connection, *_ = feedback_context
    def interrupted(tool, sandbox, arguments):
        raise RuntimeError("unexpected execution interruption")
    monkeypatch.setattr(PatchFileTool, "execute", interrupted)
    with pytest.raises(RuntimeError):
        _run(feedback_context)
    run_id = connection.execute("SELECT run_id FROM runs").fetchone()[0]
    report = inspect_run(connection, run_id)
    assert "EXECUTION_RESULT_UNKNOWN" in report["observations"]
    with pytest.raises(AgentUnknownOutcome):
        extract_verified_feedback(connection, run_id)
    assert connection.execute("SELECT status,ended_at FROM runs").fetchone()[:] == ("RUNNING", None)


@pytest.mark.parametrize("corruption", ["missing_confirmation", "wrong_terminal_reason", "wrong_validation_reference", "ended_at"])
def test_normal_runner_terminal_closure_must_be_present(feedback_context, corruption):
    connection, *_ = feedback_context
    _, run = _run(feedback_context)
    if corruption == "missing_confirmation":
        _remove_event(connection, _event(connection, run.run_id, "STEP_CONFIRMED"))
        # Frozen Step2/3 Inspector intentionally allows a result without confirmation.
        assert inspect_run(connection, run.run_id)["trace"]["consistent"]
    elif corruption == "wrong_terminal_reason":
        _payload_update(connection, _event(connection, run.run_id, "RUN_FAILED"), reason="MODEL_SAYS_FAILED")
        assert inspect_run(connection, run.run_id)["trace"]["consistent"]
    elif corruption == "wrong_validation_reference":
        _payload_update(connection, _event(connection, run.run_id, "RUN_FAILED"), validation_event_id="absent_validation")
        assert inspect_run(connection, run.run_id)["trace"]["consistent"]
    else:
        connection.execute("UPDATE runs SET ended_at=? WHERE run_id=?", ("wrong-time", run.run_id))
    with pytest.raises(AgentIntegrityError):
        extract_verified_feedback(connection, run.run_id)


@pytest.mark.parametrize("status", ["MODEL_SUCCESS", "UNKNOWN", "", 1, True])
def test_malformed_tool_result_status_is_not_accepted_as_complete_feedback(feedback_context, status):
    connection, *_ = feedback_context
    _, run = _run(feedback_context)
    _payload_update(connection, _event(connection, run.run_id, "TOOL_RESULT"), status=status)
    if type(status) is str and status:
        _payload_update(connection, _event(connection, run.run_id, "STEP_CONFIRMED"), tool_status=status)
        assert inspect_run(connection, run.run_id)["trace"]["consistent"]
    with pytest.raises(AgentIntegrityError):
        extract_verified_feedback(connection, run.run_id)


@pytest.mark.parametrize("field,value", [("step_id", "other_step"), ("tool_call_id", "other_call"),
                                        ("tool_status", "SUCCESS")])
def test_tool_failure_terminal_must_reference_exact_confirmed_invocation(feedback_context, field, value):
    connection, *_ = feedback_context
    _, run = _run(feedback_context, _plan(old="never present"))
    _payload_update(connection, _event(connection, run.run_id, "RUN_FAILED"), **{field: value})
    assert inspect_run(connection, run.run_id)["trace"]["consistent"]
    with pytest.raises(AgentIntegrityError):
        extract_verified_feedback(connection, run.run_id)


def test_feedback_limit_does_not_silently_drop_complete_tool_facts(feedback_context, monkeypatch):
    connection, *_ = feedback_context
    original = ReadFileTool.execute
    def execute(tool, sandbox, arguments):
        return replace(original(tool, sandbox, arguments), message="x" * 3000)
    monkeypatch.setattr(ReadFileTool, "execute", execute)
    plan = {"schema_version": 1, "steps": [{"step_id": f"read_{index}", "tool_name": "read_file",
        "arguments": {"path": "config.json"}} for index in range(10)]}
    _, run = _run(feedback_context, plan)
    default = extract_verified_feedback(connection, run.run_id)
    assert len(default["tool_results"]) == 10
    with pytest.raises(ValueError):
        extract_verified_feedback(connection, run.run_id, include_message_excerpts=True)


def test_duplicate_tool_result_cannot_be_silently_selected(feedback_context):
    connection, *_ = feedback_context
    _, run = _run(feedback_context)
    result = _event(connection, run.run_id, "TOOL_RESULT")
    for row in connection.execute("SELECT event_id,seq FROM events WHERE run_id=? AND seq>? ORDER BY seq DESC",
                                  (run.run_id, result["seq"])).fetchall():
        connection.execute("UPDATE events SET seq=? WHERE event_id=?", (row["seq"] + 1, row["event_id"]))
    connection.execute("INSERT INTO events(event_id,schema_version,run_id,task_id,seq,event_type,step_id,tool_call_id,occurred_at,payload_json) "
        "VALUES(?,?,?,?,?,?,?,?,?,?)", ("duplicate_result", 1, run.run_id, result["task_id"], result["seq"] + 1,
        "TOOL_RESULT", result["step_id"], result["tool_call_id"], result["occurred_at"], result["payload_json"]))
    with pytest.raises(AgentIntegrityError):
        extract_verified_feedback(connection, run.run_id)


@pytest.mark.parametrize("table,assignment", [
    ("skill_invocation_bindings", "arguments_sha256=?"),
    ("plan_run_links", "approved_plan_sha256=?"),
    ("plan_proposals", "plan_sha256=?"),
])
def test_skill_and_planning_provenance_corruption_halts_feedback(feedback_context, table, assignment):
    connection, *_ = feedback_context
    _, run = _run(feedback_context)
    _offline_rewrite(connection, table, assignment, ("0" * 64,))
    with pytest.raises(AgentIntegrityError):
        extract_verified_feedback(connection, run.run_id)


def test_changed_facts_during_separate_inspection_snapshots_are_rejected(feedback_context, monkeypatch):
    import axis_evo.agent_feedback as module
    connection, *_ = feedback_context
    _, run = _run(feedback_context)
    actual = module.inspect_run
    def changed(conn, run_id):
        report = actual(conn, run_id)
        result = _event(conn, run_id, "TOOL_RESULT")
        _payload_update(conn, result, message="Evidence changed after first inspection")
        return report
    monkeypatch.setattr(module, "inspect_run", changed)
    with pytest.raises(AgentIntegrityError):
        extract_verified_feedback(connection, run.run_id)


def test_feedback_extraction_is_query_only_and_deterministic(feedback_context):
    connection, *_ = feedback_context
    _, run = _run(feedback_context)
    before = list(connection.iterdump())
    factory = connection.row_factory
    connection.execute("PRAGMA query_only=ON")
    first = extract_verified_feedback(connection, run.run_id)
    second = extract_verified_feedback(connection, run.run_id)
    assert canonical_json_bytes(first) == canonical_json_bytes(second)
    assert list(connection.iterdump()) == before
    assert connection.row_factory is factory
    assert not connection.in_transaction


def test_feedback_rejects_and_preserves_caller_owned_transaction(feedback_context):
    connection, *_ = feedback_context
    _, run = _run(feedback_context)
    connection.execute("BEGIN")
    try:
        with pytest.raises(ValueError):
            extract_verified_feedback(connection, run.run_id)
        assert connection.in_transaction
    finally:
        connection.rollback()


def test_first_agent_context_has_no_fabricated_previous_evidence():
    context = _context()
    assert validate_feedback_context(context) == context
    assert context["prior_evidence"] is None
    assert context["previous_run_id"] is None


def test_verified_feedback_context_is_exact_and_deep_copied(feedback_context):
    connection, *_ = feedback_context
    _, run = _run(feedback_context)
    source = _context(extract_verified_feedback(connection, run.run_id))
    snapshot = validate_feedback_context(source)
    assert canonical_json_bytes(snapshot) == canonical_json_bytes(source)
    source["prior_evidence"]["tool_results"][0]["status"] = "ATTACKED"
    assert snapshot["prior_evidence"]["tool_results"][0]["status"] == "SUCCESS"


@pytest.mark.parametrize("mutation", ["extra", "schema_bool", "attempt_bool", "attempt_zero", "empty_episode",
    "first_with_run", "first_with_evidence", "later_without_evidence", "later_without_run", "wrong_previous_run",
    "false_complete", "wrong_plan_hash", "tool_status", "unknown_feedback_field", "surrogate"])
def test_malformed_feedback_context_is_rejected_before_request_building(feedback_context, mutation):
    connection, *_ = feedback_context
    _, run = _run(feedback_context)
    context = _context(extract_verified_feedback(connection, run.run_id))
    if mutation == "extra": context["model_claim"] = "verified"
    elif mutation == "schema_bool": context["schema_version"] = True
    elif mutation == "attempt_bool": context["attempt_no"] = True
    elif mutation == "attempt_zero": context["attempt_no"] = 0
    elif mutation == "empty_episode": context["episode_id"] = " "
    elif mutation == "first_with_run": context = _context(); context["previous_run_id"] = run.run_id
    elif mutation == "first_with_evidence": context["attempt_no"] = 1
    elif mutation == "later_without_evidence": context["prior_evidence"] = None
    elif mutation == "later_without_run": context["previous_run_id"] = None
    elif mutation == "wrong_previous_run": context["previous_run_id"] = "different_run"
    elif mutation == "false_complete": context["prior_evidence"]["evidence_complete"] = False
    elif mutation == "wrong_plan_hash": context["prior_evidence"]["previous_plan_sha256"] = "0" * 63
    elif mutation == "tool_status": context["prior_evidence"]["tool_results"][0]["status"] = "UNKNOWN"
    elif mutation == "unknown_feedback_field": context["prior_evidence"]["model_attribution"] = "SKILL_FAULT"
    else: context["episode_id"] = "invalid\ud800"
    with pytest.raises(ValueError):
        validate_feedback_context(context)
