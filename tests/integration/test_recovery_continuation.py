"""Exact approval consumes one reservation and executes only the approved suffix."""

import hashlib
import json
from pathlib import Path
import sqlite3
import sys

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from test_recovery_storage import recovery_source, proposal_for, recovery_rows
from test_recovery_manager import source_facts, corrupt
from axis_evo.checkpoint_manager import verify_checkpoint
from axis_evo.hashing import canonical_json_bytes
from axis_evo.inspector import inspect_run
from axis_evo.recovery_continuation import execute_approved_recovery
from axis_evo.recovery_manager import inspect_recovery_case
from axis_evo.task_spec import load_task_spec
from axis_evo.tools import PatchFileTool, WriteFileTool


@pytest.fixture
def recovery_two_step_source(tmp_path):
    from recovery_harness import build_source, open_connection, registry, boundary
    from axis_evo.recovery_storage import initialize_recovery_schema
    info = build_source(tmp_path / "two-step", remaining_steps=2)
    info = {**info, **{key: Path(info[key]) for key in ("root", "source_workspace", "task_path", "database")}}
    c = open_connection(info)
    initialize_recovery_schema(c)
    (info["root"] / "recovery-assets").mkdir()
    info.update(connection=c, registry=registry(), boundary=boundary(info))
    try:
        yield info
    finally:
        c.close()


def execute(info, case, proposal, approval=None):
    return execute_approved_recovery(info["connection"], case.case_id, proposal.proposal_id,
                                    proposal.recovery_sha256 if approval is None else approval,
                                    info["registry"], boundary=info["boundary"])


def test_real_recovery_uses_adopted_state_and_only_remaining_step(recovery_source, monkeypatch):
    info = recovery_source
    c = info["connection"]
    original_source = source_facts(c, info["source_run_id"])
    case, assessment, proposal = proposal_for(info)
    calls = []
    original_patch, original_write = PatchFileTool.execute, WriteFileTool.execute
    def patch(tool, sandbox, arguments):
        calls.append((tool.name, dict(arguments)))
        return original_patch(tool, sandbox, arguments)
    def write(tool, sandbox, arguments):
        assert not c.in_transaction
        dispatch = c.execute("SELECT * FROM main.recovery_dispatches WHERE case_id=?", (case.case_id,)).fetchone()
        assert dispatch is not None
        child = c.execute("SELECT * FROM main.runs WHERE run_id=?", (dispatch["reserved_child_run_id"],)).fetchone()
        assert child["workspace_path"] == str(sandbox.root)
        assert (sandbox.root / "config.json").read_bytes() == b'{"timeout": 20}\n'
        calls.append((tool.name, dict(arguments)))
        return original_write(tool, sandbox, arguments)
    monkeypatch.setattr(PatchFileTool, "execute", patch)
    monkeypatch.setattr(WriteFileTool, "execute", write)
    child = execute(info, case, proposal)
    assert child.status == "COMPLETED"
    assert calls == [("write_file", {"path": "done.txt", "content": "completed\n"})]
    assert child.run_id != info["source_run_id"]
    assert child.task_spec_sha256 != c.execute("SELECT task_spec_sha256 FROM main.runs WHERE run_id=?", (info["source_run_id"],)).fetchone()[0]
    workspace = Path(child.workspace_path)
    assert workspace != info["source_workspace"]
    assert (workspace / "config.json").read_bytes() == b'{"timeout": 20}\n'
    assert (workspace / "done.txt").read_bytes() == b"completed\n"
    assert not (info["source_workspace"] / "done.txt").exists()
    assert original_source == source_facts(c, info["source_run_id"])
    assert not verify_checkpoint(c, info["checkpoint_id"])["integrity_issues"]
    source = inspect_run(c, info["source_run_id"])
    assert "EXECUTION_RESULT_UNKNOWN" in source["observations"]
    assert "EXTERNAL_STATE_CHANGED" in source["observations"]
    events = [dict(row) for row in c.execute("SELECT * FROM main.events WHERE run_id=? ORDER BY seq", (child.run_id,))]
    assert [row["step_id"] for row in events if row["event_type"] == "STEP_PLANNED"] == ["third"]
    assert any(row["event_type"] == "VALIDATION_PASSED" for row in events)
    assert events[-1]["event_type"] == "RUN_COMPLETED"
    child_bindings = [dict(row) for row in c.execute("SELECT * FROM main.skill_invocation_bindings WHERE run_id=?", (child.run_id,))]
    assert len(child_bindings) == 1
    assert {key: child_bindings[0][key] for key in ("skill_id", "skill_version")} == info["skill_ref"]
    old_calls = {row[0] for row in c.execute("SELECT tool_call_id FROM main.skill_invocation_bindings WHERE run_id=?", (info["source_run_id"],))}
    assert child_bindings[0]["tool_call_id"] not in old_calls
    report = inspect_recovery_case(c, case.case_id)
    assert report["state"] == "RECOVERY_SUCCEEDED"
    assert report["child_run_id"] == child.run_id


@pytest.mark.parametrize("approval", [None, "", "0" * 64, "wrong", True])
def test_missing_or_wrong_approval_never_dispatches(recovery_source, approval):
    info = recovery_source
    c = info["connection"]
    case, assessment, proposal = proposal_for(info)
    before = recovery_rows(c)
    with pytest.raises((ValueError, TypeError)):
        execute_approved_recovery(c, case.case_id, proposal.proposal_id, approval,
                                  info["registry"], boundary=info["boundary"])
    assert recovery_rows(c) == before
    assert c.execute("SELECT COUNT(*) FROM main.runs").fetchone()[0] == 1


def test_uppercase_digest_is_not_equivalent_approval(recovery_source):
    info = recovery_source
    case, assessment, proposal = proposal_for(info)
    assert proposal.recovery_sha256.upper() != proposal.recovery_sha256
    with pytest.raises(ValueError):
        execute(info, case, proposal, proposal.recovery_sha256.upper())
    assert info["connection"].execute("SELECT COUNT(*) FROM main.recovery_dispatches").fetchone()[0] == 0


def test_proposal_digest_covers_exact_canonical_recovery_facts(recovery_source):
    info = recovery_source
    case, assessment, proposal = proposal_for(info)
    assert proposal.fact_json == canonical_json_bytes(proposal.data).decode("utf-8")
    assert proposal.recovery_sha256 == hashlib.sha256(proposal.fact_json.encode("utf-8")).hexdigest()
    detached = proposal.data
    detached["remaining_plan"][0]["arguments"]["content"] = "unauthorized replacement"
    assert proposal.data["remaining_plan"][0]["arguments"]["content"] == "completed\n"
    child = execute(info, case, proposal)
    assert (Path(child.workspace_path) / "done.txt").read_bytes() == b"completed\n"


def test_same_proposal_cannot_be_consumed_twice(recovery_source):
    info = recovery_source
    c = info["connection"]
    case, assessment, proposal = proposal_for(info)
    child = execute(info, case, proposal)
    before = recovery_rows(c)
    with pytest.raises((ValueError, sqlite3.Error)):
        execute(info, case, proposal)
    assert recovery_rows(c) == before
    assert c.execute("SELECT COUNT(*) FROM main.runs").fetchone()[0] == 2
    assert c.execute("SELECT COUNT(*) FROM main.events WHERE run_id=? AND event_type='TOOL_INTENT'", (child.run_id,)).fetchone()[0] == 1


@pytest.mark.parametrize("mutation", ["source_file", "extra_source_file", "source_event", "seed_file", "derived_task"])
def test_approval_becomes_stale_after_source_or_derived_input_change(recovery_source, mutation):
    info = recovery_source
    c = info["connection"]
    case, assessment, proposal = proposal_for(info)
    if mutation == "source_file":
        (info["source_workspace"] / "config.json").write_bytes(b'{"timeout": 21}\n')
    elif mutation == "extra_source_file":
        (info["source_workspace"] / "unexplained.txt").write_bytes(b"external state")
    elif mutation == "source_event":
        c.execute("UPDATE main.events SET occurred_at='corrupted' WHERE run_id=? AND seq=1", (info["source_run_id"],))
    else:
        assets = info["root"] / "recovery-assets"
        tasks = []
        for path in assets.rglob("*.json"):
            value = json.loads(path.read_text(encoding="utf-8"))
            if type(value) is dict and set(value) == {"schema_version", "task_id", "title", "goal", "workspace", "acceptance"}:
                tasks.append((path, value))
        assert len(tasks) == 1
        task_path, task = tasks[0]
        if mutation == "seed_file":
            (task_path.parent / task["workspace"]["seed_dir"] / "config.json").write_bytes(b'{"timeout": 21}\n')
        else:
            task["title"] = "stale task identity"
            task_path.write_bytes(canonical_json_bytes(task))
    before = recovery_rows(c)
    with pytest.raises(ValueError):
        execute(info, case, proposal)
    assert recovery_rows(c) == before
    assert c.execute("SELECT COUNT(*) FROM main.runs").fetchone()[0] == 1


def test_corrupted_persisted_remaining_plan_fails_closed(recovery_source):
    info = recovery_source
    c = info["connection"]
    case, assessment, proposal = proposal_for(info)
    value = proposal.data
    value["remaining_plan"][0]["arguments"]["content"] = "forged completion"
    text = canonical_json_bytes(value).decode("utf-8")
    corrupt(c, "recovery_proposals", "UPDATE main.recovery_proposals SET fact_json=?,fact_sha256=?",
            (text, hashlib.sha256(text.encode("utf-8")).hexdigest()))
    with pytest.raises(ValueError):
        execute(info, case, proposal)
    assert c.execute("SELECT COUNT(*) FROM main.recovery_dispatches").fetchone()[0] == 0
    assert c.execute("SELECT COUNT(*) FROM main.runs").fetchone()[0] == 1


def test_child_failure_preserves_source_and_records_failed_recovery(recovery_source, monkeypatch):
    from axis_evo.models import ToolResult
    info = recovery_source
    c = info["connection"]
    case, assessment, proposal = proposal_for(info)
    original = source_facts(c, info["source_run_id"])
    monkeypatch.setattr(WriteFileTool, "execute", lambda self, sandbox, arguments:
                        ToolResult("FAILED", "test-only normal tool failure", 0.0, {}))
    child = execute(info, case, proposal)
    assert child.status == "FAILED"
    assert source_facts(c, info["source_run_id"]) == original
    report = inspect_recovery_case(c, case.case_id)
    assert report["state"] == "RECOVERY_FAILED"
    assert report["child_run_id"] == child.run_id
    with pytest.raises(ValueError):
        execute(info, case, proposal)


def test_concurrent_approval_consumes_only_one_dispatch(recovery_source):
    from concurrent.futures import ThreadPoolExecutor
    from recovery_harness import open_connection, registry
    info = recovery_source
    c = info["connection"]
    case, assessment, proposal = proposal_for(info)
    def attempt(_):
        connection = open_connection(info)
        try:
            try:
                run = execute_approved_recovery(connection, case.case_id, proposal.proposal_id,
                    proposal.recovery_sha256, registry(), boundary=info["boundary"])
            except (ValueError, sqlite3.Error):
                return "REJECTED"
            return run.run_id
        finally:
            connection.close()
    with ThreadPoolExecutor(max_workers=2) as executor:
        results = list(executor.map(attempt, range(2)))
    assert results.count("REJECTED") == 1
    child_id = next(value for value in results if value != "REJECTED")
    assert c.execute("SELECT COUNT(*) FROM main.recovery_dispatches").fetchone()[0] == 1
    assert c.execute("SELECT COUNT(*) FROM main.runs").fetchone()[0] == 2
    assert c.execute("SELECT COUNT(*) FROM main.events WHERE run_id=? AND event_type='TOOL_INTENT'", (child_id,)).fetchone()[0] == 1


def test_custom_tool_cannot_be_smuggled_through_builtin_name(recovery_source):
    from axis_evo.plugins import PluginRegistry
    info = recovery_source
    c = info["connection"]
    case, assessment, proposal = proposal_for(info)
    callbacks = []
    class PretendWrite:
        name = "write_file"
        mutating = True
        def declared_targets(self, arguments):
            callbacks.append("targets")
            return [arguments["path"]]
        def execute(self, sandbox, arguments):
            callbacks.append("execute")
            raise AssertionError("unauthorized tool callback")
    untrusted = PluginRegistry()
    untrusted.register(PretendWrite())
    with pytest.raises(ValueError):
        execute_approved_recovery(c, case.case_id, proposal.proposal_id, proposal.recovery_sha256,
                                  untrusted, boundary=info["boundary"])
    assert callbacks == []
    assert c.execute("SELECT COUNT(*) FROM main.recovery_dispatches").fetchone()[0] == 0


@pytest.mark.parametrize("damage", ["card_hash", "plan_hash", "checkpoint_hash"])
def test_exact_source_provenance_corruption_refuses_approved_execution(recovery_source, damage):
    info = recovery_source
    c = info["connection"]
    case, assessment, proposal = proposal_for(info)
    if damage == "card_hash":
        corrupt(c, "skill_versions", "UPDATE main.skill_versions SET card_sha256=?", ("0" * 64,))
    elif damage == "plan_hash":
        corrupt(c, "plan_proposals", "UPDATE main.plan_proposals SET plan_sha256=?", ("0" * 64,))
    else:
        corrupt(c, "checkpoint_records", "UPDATE main.checkpoint_records SET snapshot_sha256=?", ("0" * 64,))
    with pytest.raises(ValueError):
        execute(info, case, proposal)
    assert c.execute("SELECT COUNT(*) FROM main.recovery_dispatches").fetchone()[0] == 0
    assert c.execute("SELECT COUNT(*) FROM main.runs").fetchone()[0] == 1


def reanchor_outcome_to_child(c, case_id, child_run_id):
    """Rehash administrator corruption to challenge semantics, not only hashes."""
    from axis_evo.recovery_continuation import _child_facts
    from axis_evo.recovery_reconciliation import digest
    value = json.loads(c.execute("SELECT fact_json FROM main.recovery_outcomes WHERE case_id=?", (case_id,)).fetchone()[0])
    value["child_evidence_sha256"] = digest(_child_facts(c, child_run_id))
    text = canonical_json_bytes(value).decode("utf-8")
    corrupt(c, "recovery_outcomes", "UPDATE main.recovery_outcomes SET fact_json=?,fact_sha256=? WHERE case_id=?",
            (text, hashlib.sha256(text.encode("utf-8")).hexdigest(), case_id))


def test_completed_child_with_only_proper_plan_prefix_is_inconsistent(recovery_two_step_source):
    info = recovery_two_step_source
    c = info["connection"]
    case, assessment, proposal = proposal_for(info)
    child = execute(info, case, proposal)
    rows = [dict(row) for row in c.execute("SELECT * FROM main.events WHERE run_id=? ORDER BY seq", (child.run_id,))]
    planned = [row for row in rows if row["event_type"] == "STEP_PLANNED"]
    assert len(planned) == 2
    omitted_call = planned[-1]["tool_call_id"]
    kept = [row for row in rows if row["tool_call_id"] != omitted_call]
    c.execute("DELETE FROM main.events WHERE run_id=?", (child.run_id,))
    for seq, row in enumerate(kept, 1):
        row["seq"] = seq
        c.execute("INSERT INTO main.events (" + ",".join(row) + ") VALUES (" + ",".join("?" for _ in row) + ")", tuple(row.values()))
    corrupt(c, "skill_invocation_bindings", "DELETE FROM main.skill_invocation_bindings WHERE run_id=? AND tool_call_id=?", (child.run_id, omitted_call))
    reanchor_outcome_to_child(c, case.case_id, child.run_id)
    assert inspect_run(c, child.run_id)["trace"]["consistent"] is True
    report = inspect_recovery_case(c, case.case_id)
    assert report["state"] == "HALTED_INTEGRITY"
    assert report["integrity_issues"]


def test_failed_child_tool_followed_by_completed_run_is_inconsistent(recovery_source):
    info = recovery_source
    c = info["connection"]
    case, assessment, proposal = proposal_for(info)
    child = execute(info, case, proposal)
    for kind, field in (("TOOL_RESULT", "status"), ("STEP_CONFIRMED", "tool_status")):
        row = c.execute("SELECT event_id,payload_json FROM main.events WHERE run_id=? AND event_type=?", (child.run_id, kind)).fetchone()
        payload = json.loads(row["payload_json"])
        payload[field] = "FAILED"
        c.execute("UPDATE main.events SET payload_json=? WHERE event_id=?", (canonical_json_bytes(payload).decode("utf-8"), row["event_id"]))
    reanchor_outcome_to_child(c, case.case_id, child.run_id)
    assert inspect_run(c, child.run_id)["trace"]["consistent"] is True
    report = inspect_recovery_case(c, case.case_id)
    assert report["state"] == "HALTED_INTEGRITY"
    assert report["integrity_issues"]


def test_same_count_child_event_mutation_before_outcome_publication_is_rejected(recovery_source, monkeypatch):
    import axis_evo.recovery_continuation as module
    info = recovery_source
    c = info["connection"]
    case, assessment, proposal = proposal_for(info)
    original_inspect = module.inspect_child
    def changed_after_verification(connection, approved, dispatch):
        report = original_inspect(connection, approved, dispatch)
        row = connection.execute("SELECT event_id,payload_json FROM main.events WHERE run_id=? AND event_type='TOOL_RESULT'",
                                 (approved.data["reserved_child_run_id"],)).fetchone()
        payload = json.loads(row["payload_json"])
        payload["message"] = "changed after terminal verification"
        connection.execute("UPDATE main.events SET payload_json=? WHERE event_id=?",
                           (canonical_json_bytes(payload).decode("utf-8"), row["event_id"]))
        return report
    monkeypatch.setattr(module, "inspect_child", changed_after_verification)
    with pytest.raises(ValueError, match="changed"):
        execute(info, case, proposal)
    assert c.execute("SELECT COUNT(*) FROM main.recovery_outcomes").fetchone()[0] == 0
    assert c.execute("SELECT COUNT(*) FROM main.recovery_dispatches").fetchone()[0] == 1
    child = c.execute("SELECT status FROM main.runs WHERE run_id=?", (proposal.data["reserved_child_run_id"],)).fetchone()
    assert child["status"] == "COMPLETED"
