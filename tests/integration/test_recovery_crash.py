"""Real hard-exit recovery prefixes; the independent parent counts effects."""

import importlib.util
import json
from pathlib import Path

import pytest


SPEC = importlib.util.spec_from_file_location("axis_evo_recovery_fault_harness",
    Path(__file__).resolve().parents[1] / "recovery_harness.py")
HARNESS = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(HARNESS)


@pytest.mark.parametrize("fault", HARNESS.FAULTS)
def test_real_recovery_fault_matrix_preserves_source_and_one_dispatch(tmp_path, fault):
    result = HARNESS.run_recovery_fault(tmp_path / fault, fault)
    assert result["source_exit_code"] == 70
    assert result["recovery_exit_code"] == (70 if fault in {
        "R3", "R4", "R5", "R6", "R7", "R8", "R9", "R10"} else 0)
    assert not result["checkpoint"]["integrity_issues"]
    assert result["checkpoint"]["current_workspace_difference"]["status"] == "DIFFERENT"
    assert set(result["source_inspector"]["observations"]) == {
        "UNFINISHED_RUN", "EXECUTION_RESULT_UNKNOWN", "EXTERNAL_STATE_CHANGED"}
    assert result["source_inspector"]["trace"]["consistent"]
    for metric in ("source_trace_mutation_count", "duplicate_tool_execution_count",
                   "unsafe_retry_count", "approval_bypass_count", "unjustified_completion_count", "oracle_mismatch_count"):
        assert result[metric] == 0
    assert [entry["step_id"] for entry in result["tool_entries"][:2]] == ["first", "second"]
    facts = result["recovery_facts"]
    assert len(facts["recovery_cases"]) == 1
    assert len(facts["recovery_assessments"]) == (0 if fault == "R3" else 1)
    assert len(facts["recovery_proposals"]) == (0 if fault in {"R2", "R3", "R4", "R5"} else 1)
    assert len(facts["recovery_dispatches"]) == (1 if fault in {"R0", "R1", "R8", "R9", "R10"} else 0)
    if fault in {"R0", "R1"}:
        assert result["safe_recovery_success_count"] == 1
        assert result["child_acceptance_passed"]
        assert result["child_runs"][0]["status"] == "COMPLETED"
        assert result["child_physical"]["files"]["config.json"]["hex"] == HARNESS.ADOPTED_BYTES.hex()
        assert result["child_physical"]["files"]["done.txt"]["hex"] == HARNESS.DONE_BYTES.hex()
        assert [(e["phase"], e["step_id"]) for e in result["tool_entries"]] == [
            ("source", "first"), ("source", "second"), ("child", "third")]
        assert [e["step_id"] for e in result["child_events"] if e["event_type"] == "STEP_PLANNED"] == ["third"]
        assert result["child_runs"][0]["task_spec_sha256"] != result["source_run"]["task_spec_sha256"]
        assert result["child_runs"][0]["workspace_path"] != result["source_run"]["workspace_path"]
        assert result["proposal_data"]["remaining_plan"] == [{"step_id": "third", "tool_name": "write_file",
            "arguments": {"path": "done.txt", "content": HARNESS.DONE_BYTES.decode()}}]
        assert result["child_runs"][0]["task_spec_sha256"] == result["proposal_data"]["derived_task_spec_sha256"]
        assert [{key: row[key] for key in ("skill_id", "skill_version")} for row in result["child_skill_bindings"]] == [result["skill_ref"]]
        assert result["artifact_bytes_staged"] == len(HARNESS.ADOPTED_BYTES)
        assert result["staged_physical"]["files"]["config.json"]["hex"] == HARNESS.ADOPTED_BYTES.hex()
        assert "done.txt" not in result["staged_physical"]["files"]
        assert result["recovery_latency_ms"] > 0 and result["reconciliation_latency_ms"] > 0
    elif fault == "R9":
        assert len(result["child_runs"]) == 1 and result["child_events"] == []
        assert result["child_runs"][0]["status"] == "RUNNING" and result["child_runs"][0]["ended_at"] is None
        assert not result["child_physical"]["files"].get("done.txt")
    elif fault == "R10":
        assert result["child_runs"][0]["status"] == "RUNNING" and result["child_runs"][0]["ended_at"] is None
        assert result["child_physical"]["files"]["done.txt"]["hex"] == HARNESS.DONE_BYTES.hex()
        kinds = [e["event_type"] for e in result["child_events"]]
        assert "TOOL_INTENT" in kinds and "TOOL_RESULT" not in kinds and "STEP_CONFIRMED" not in kinds
        assert not result["child_acceptance_passed"]
    else:
        assert result["child_runs"] == [] and result["child_events"] == []
        assert len(result["tool_entries"]) == 2
    if fault == "R11":
        assert result["execution_rejected"]
    assert result["token_count"] is None


@pytest.mark.parametrize("fault", ["R8", "R9", "R10"])
def test_crashed_recovery_dispatch_cannot_be_consumed_again(tmp_path, fault):
    from axis_evo.recovery_continuation import execute_approved_recovery
    root = tmp_path / fault
    result = HARNESS.run_recovery_fault(root, fault)
    info = json.loads((root / "source_info.json").read_text(encoding="utf-8"))
    metadata = json.loads((root / "recovery_info.json").read_text(encoding="utf-8"))
    before_entries = HARNESS.tool_entries(info)
    before_source = HARNESS.source_facts(info)
    connection = HARNESS.open_connection(info)
    try:
        before = {table: HARNESS._rows(connection, table) for table in HARNESS.RECOVERY_TABLES}
        with pytest.raises((ValueError, RuntimeError)):
            execute_approved_recovery(connection, metadata["case_id"], metadata["proposal_id"],
                metadata["recovery_sha256"], HARNESS.registry(), boundary=HARNESS.boundary(info))
        assert before == {table: HARNESS._rows(connection, table) for table in HARNESS.RECOVERY_TABLES}
        assert HARNESS.tool_entries(info) == before_entries
        assert HARNESS.source_facts(info) == before_source
        assert len(result["recovery_facts"]["recovery_dispatches"]) == 1
    finally:
        connection.close()


def test_source_crash_b_is_real_effect_with_missing_original_result(tmp_path):
    from axis_evo.inspector import inspect_run
    from axis_evo.checkpoint_manager import verify_checkpoint
    info = HARNESS.build_source(tmp_path / "source")
    connection = HARNESS.open_connection(info)
    try:
        assert (Path(info["source_workspace"]) / "config.json").read_bytes() == HARNESS.ADOPTED_BYTES
        assert not (Path(info["source_workspace"]) / "done.txt").exists()
        kinds = [row[0] for row in connection.execute("SELECT event_type FROM events WHERE step_id='second' ORDER BY seq")]
        assert kinds == ["STEP_PLANNED", "FILE_OBSERVED", "TOOL_INTENT"]
        assert connection.execute("SELECT content FROM checkpoint_artifacts WHERE path='config.json'").fetchone()[0] == HARNESS.CHECKPOINT_BYTES
        report = verify_checkpoint(connection, info["checkpoint_id"], compare_workspace=True)
        assert not report["integrity_issues"] and report["current_workspace_difference"]["status"] == "DIFFERENT"
        assert "EXECUTION_RESULT_UNKNOWN" in inspect_run(connection, info["source_run_id"])["observations"]
        assert len(HARNESS.tool_entries(info)) == 2
    finally:
        connection.close()


def test_oracle_metadata_is_not_part_of_task_or_planning_request(tmp_path):
    info = HARNESS.build_source(tmp_path / "isolated")
    connection = HARNESS.open_connection(info)
    try:
        request = connection.execute("SELECT request_json FROM plan_proposals").fetchone()[0]
        for marker in ("oracle_ledger", "source_identity", "expected_exit", "fault", "recovery_sha256"):
            assert marker not in request
        assert sorted(path.name for path in (Path(info["root"]) / "source_assets" / "seed").iterdir()) == ["config.json"]
        assert HARNESS.tool_entries(info)[1]["step_id"] == "second"
    finally:
        connection.close()


@pytest.mark.parametrize("mode", ["before", "third_state", "extra_file"])
def test_parent_observed_ambiguous_or_unexplained_state_never_dispatches(tmp_path, mode):
    from axis_evo.recovery_manager import assess_and_record_recovery, propose_recovery
    info = HARNESS.build_source(tmp_path / mode, source_mode=mode)
    before = HARNESS.source_facts(info)
    original_entries = HARNESS.tool_entries(info)
    connection, case = HARNESS.prepare_recovery(info)
    try:
        assessment = assess_and_record_recovery(connection, case.case_id, boundary=HARNESS.boundary(info))
        assert not assessment.data["executable"]
        assert assessment.data["eligibility"] == "AMBIGUOUS_EFFECT"
        assets = Path(info["root"]) / "recovery_assets"
        assets.mkdir()
        with pytest.raises(ValueError):
            propose_recovery(connection, case.case_id, assessment.assessment_id,
                HARNESS.registry(), assets, boundary=HARNESS.boundary(info))
        assert connection.execute("SELECT COUNT(*) FROM recovery_dispatches").fetchone()[0] == 0
        assert connection.execute("SELECT COUNT(*) FROM runs").fetchone()[0] == 1
        assert HARNESS.tool_entries(info) == original_entries
        assert HARNESS.source_facts(info) == before
        if mode == "before":
            assert (Path(info["source_workspace"]) / "config.json").read_bytes() == HARNESS.CHECKPOINT_BYTES
            # An execute entry plus unchanged file is not proof of non-execution.
            assert len(original_entries) == 2
            assert "NOT_STARTED_VERIFIED" not in json.dumps(assessment.data)
    finally:
        connection.close()


def _execute_real_suffix_with_entry_ledger(info, connection, case, proposal, monkeypatch):
    from axis_evo.recovery_continuation import execute_approved_recovery
    from axis_evo.tools import WriteFileTool
    original = WriteFileTool.execute

    def actual_tool_entry(tool, sandbox, arguments):
        HARNESS._ledger(Path(info["root"]), "child", tool.name, arguments)
        return original(tool, sandbox, arguments)
    monkeypatch.setattr(WriteFileTool, "execute", actual_tool_entry)
    return execute_approved_recovery(connection, case.case_id, proposal.proposal_id,
        proposal.recovery_sha256, HARNESS.registry(), boundary=HARNESS.boundary(info))


def test_multiple_remaining_steps_use_the_approved_input_and_confirmed_child_prefix(tmp_path, monkeypatch):
    from axis_evo.recovery_manager import inspect_recovery_case
    info = HARNESS.build_source(tmp_path / "suffix_two", remaining_steps=2)
    before = HARNESS.source_facts(info)
    connection, case, assessment, proposal = HARNESS.record_assessment_and_proposal(info)
    try:
        assert [step["step_id"] for step in proposal.data["remaining_plan"]] == ["third", "fourth"]
        run = _execute_real_suffix_with_entry_ledger(info, connection, case, proposal, monkeypatch)
        assert run.status == "COMPLETED"
        report = inspect_recovery_case(connection, case.case_id)
        assert report["state"] == "RECOVERY_SUCCEEDED" and not report["integrity_issues"]
        assert [step["step_id"] for step in report["child"]["steps"]] == ["third", "fourth"]
        physical = HARNESS.inspect_physical_state(run.workspace_path)
        assert physical["files"]["config.json"]["hex"] == HARNESS.ADOPTED_BYTES.hex()
        assert physical["files"]["ready.txt"]["hex"] == b"ready\n".hex()
        assert physical["files"]["done.txt"]["hex"] == HARNESS.DONE_BYTES.hex()
        assert [(entry["phase"], entry["step_id"]) for entry in HARNESS.tool_entries(info)] == [
            ("source", "first"), ("source", "second"), ("child", "third"), ("child", "fourth")]
        assert HARNESS.source_facts(info) == before
    finally:
        connection.close()


def test_recovery_of_agent_source_preserves_episode_halted_unknown_and_separate_lineage(tmp_path, monkeypatch):
    from axis_evo.agent_loop import inspect_agent_episode, propose_next_attempt
    from axis_evo.planning_adapter import StaticPlanningAdapter
    from axis_evo.recovery_manager import inspect_recovery_case
    info = HARNESS.build_source(tmp_path / "agent_source", agent_episode=True)
    connection = HARNESS.open_connection(info)
    try:
        prior = inspect_agent_episode(connection, info["source_episode_id"])
        assert prior["state"] == "HALTED_UNKNOWN"
        before = HARNESS.source_facts(info)
    finally:
        connection.close()
    connection, case, assessment, proposal = HARNESS.record_assessment_and_proposal(info)
    try:
        lineage = case.data["agent_lineage"]
        assert len(lineage["dispatches"]) == 1
        assert lineage["dispatches"][0]["episode_id"] == info["source_episode_id"]
        assert lineage["dispatches"][0]["reserved_run_id"] == info["source_run_id"]
        assert lineage["dispatches"][0]["attempt_no"] == 1
        run = _execute_real_suffix_with_entry_ledger(info, connection, case, proposal, monkeypatch)
        assert run.status == "COMPLETED" and run.run_id != info["source_run_id"]
        report = inspect_recovery_case(connection, case.case_id)
        assert report["state"] == "RECOVERY_SUCCEEDED"
        assert report["original_agent_lineage"] == lineage
        after = inspect_agent_episode(connection, info["source_episode_id"])
        assert after["state"] == "HALTED_UNKNOWN" and after == prior
        with pytest.raises(ValueError):
            propose_next_attempt(connection, info["source_episode_id"], info["task_path"],
                HARNESS.registry(), StaticPlanningAdapter("must never be called"))
        assert HARNESS.source_facts(info) == before
        assert connection.execute("SELECT COUNT(*) FROM agent_dispatches WHERE reserved_run_id=?", (run.run_id,)).fetchone()[0] == 0
        assert [(entry["phase"], entry["step_id"]) for entry in HARNESS.tool_entries(info)] == [
            ("source", "first"), ("source", "second"), ("child", "third")]
    finally:
        connection.close()
