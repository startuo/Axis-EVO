"""Cases and assessments preserve source facts and expose uncertain outcomes."""

from dataclasses import FrozenInstanceError
import hashlib
import json
from pathlib import Path
import sqlite3
import sys

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from recovery_harness import build_source, open_connection, registry, boundary
from test_recovery_storage import recovery_source, case_for, proposal_for, recovery_rows
from axis_evo.hashing import canonical_json_bytes
from axis_evo.recovery_manager import (
    assess_recovery, assess_and_record_recovery, create_recovery_case,
    inspect_recovery_case, propose_recovery,
)
from axis_evo.recovery_storage import initialize_recovery_schema


def source_facts(c, source_run_id):
    return {"run": [tuple(row) for row in c.execute("SELECT * FROM main.runs WHERE run_id=?", (source_run_id,))],
            "events": [tuple(row) for row in c.execute("SELECT * FROM main.events WHERE run_id=? ORDER BY seq", (source_run_id,))],
            "bindings": [tuple(row) for row in c.execute("SELECT * FROM main.skill_invocation_bindings WHERE run_id=? ORDER BY tool_call_id", (source_run_id,))],
            "checkpoint_records": [tuple(row) for row in c.execute("SELECT * FROM main.checkpoint_records WHERE run_id=? ORDER BY checkpoint_id", (source_run_id,))],
            "checkpoint_artifacts": [tuple(row) for row in c.execute("SELECT a.* FROM main.checkpoint_artifacts a JOIN main.checkpoint_records r USING(checkpoint_id) WHERE r.run_id=? ORDER BY checkpoint_id,path", (source_run_id,))]}


def application_facts(c):
    names = [row[0] for row in c.execute("SELECT name FROM main.sqlite_master WHERE type='table' AND name NOT LIKE 'sqlite_%' ORDER BY name")]
    return {name: [tuple(row) for row in c.execute("SELECT * FROM main." + name + " ORDER BY 1")]
            for name in names}


def corrupt(c, table, sql, parameters=()):
    """Test-only administrator damage, restoring the exact production guards."""
    guards = list(c.execute("SELECT name,sql FROM main.sqlite_master WHERE type='trigger' AND tbl_name=?", (table,)))
    c.execute("PRAGMA foreign_keys=OFF")
    c.execute("PRAGMA ignore_check_constraints=ON")
    try:
        for name, ddl in guards:
            c.execute("DROP TRIGGER main." + name)
        c.execute(sql, parameters)
        for name, ddl in guards:
            c.execute(ddl)
    finally:
        c.execute("PRAGMA ignore_check_constraints=OFF")
        c.execute("PRAGMA foreign_keys=ON")


def test_case_and_assessment_creation_do_not_mutate_source_history(recovery_source):
    info = recovery_source
    c = info["connection"]
    before = source_facts(c, info["source_run_id"])
    case = case_for(info)
    assessment = assess_and_record_recovery(c, case.case_id, boundary=info["boundary"])
    assert assessment.data["executable"] is True
    assert source_facts(c, info["source_run_id"]) == before
    assert c.execute("SELECT COUNT(*) FROM main.runs").fetchone()[0] == 1
    assert c.execute("SELECT COUNT(*) FROM main.recovery_dispatches").fetchone()[0] == 0


def test_case_and_assessment_are_detached_immutable_facts(recovery_source):
    info = recovery_source
    c = info["connection"]
    case = case_for(info)
    original = case.data
    detached = case.data
    detached["source_run_id"] = "mutated-caller-copy"
    assert case.data == original
    with pytest.raises(FrozenInstanceError):
        case.fact_json = "{}"
    assessment = assess_and_record_recovery(c, case.case_id, boundary=info["boundary"])
    value = assessment.data
    value["executable"] = False
    assert assessment.data["executable"] is True


def test_duplicate_case_for_same_source_is_rejected(recovery_source):
    info = recovery_source
    case = case_for(info)
    with pytest.raises((ValueError, sqlite3.IntegrityError)):
        create_recovery_case(info["connection"], info["source_run_id"], info["checkpoint_id"], recovery_case_id="second_case")
    assert info["connection"].execute("SELECT COUNT(*) FROM main.recovery_cases").fetchone()[0] == 1
    assert inspect_recovery_case(info["connection"], case.case_id)["source_run_id"] == info["source_run_id"]


@pytest.mark.parametrize("which", ["missing_source", "missing_checkpoint"])
def test_missing_source_or_checkpoint_never_creates_case(recovery_source, which):
    info = recovery_source
    c = info["connection"]
    with pytest.raises((ValueError, KeyError)):
        create_recovery_case(c, "missing" if which == "missing_source" else info["source_run_id"],
                            "missing" if which == "missing_checkpoint" else info["checkpoint_id"])
    assert c.execute("SELECT COUNT(*) FROM main.recovery_cases").fetchone()[0] == 0


def test_completed_source_cannot_be_dispatched_as_recovery(tmp_path):
    info = build_source(tmp_path / "completed", source_mode="completed")
    c = open_connection(info)
    initialize_recovery_schema(c)
    try:
        with pytest.raises(ValueError):
            create_recovery_case(c, info["source_run_id"], info["checkpoint_id"])
        assert c.execute("SELECT COUNT(*) FROM main.recovery_dispatches").fetchone()[0] == 0
    finally:
        c.close()


def test_read_only_assess_and_inspect_are_deterministic_and_leave_all_facts_unchanged(recovery_source):
    info = recovery_source
    c = info["connection"]
    case = case_for(info)
    before = application_facts(c)
    schema = [tuple(row) for row in c.execute("SELECT * FROM main.sqlite_master ORDER BY name")]
    workspace = {p.relative_to(info["source_workspace"]).as_posix(): p.read_bytes()
                 for p in info["source_workspace"].rglob("*") if p.is_file()}
    c.execute("PRAGMA query_only=ON")
    first = assess_recovery(c, case.case_id, boundary=info["boundary"])
    assert first == assess_recovery(c, case.case_id, boundary=info["boundary"])
    report = inspect_recovery_case(c, case.case_id)
    assert report == inspect_recovery_case(c, case.case_id)
    assert json.loads(json.dumps(report)) == report
    assert application_facts(c) == before
    assert schema == [tuple(row) for row in c.execute("SELECT * FROM main.sqlite_master ORDER BY name")]
    assert workspace == {p.relative_to(info["source_workspace"]).as_posix(): p.read_bytes()
                         for p in info["source_workspace"].rglob("*") if p.is_file()}


@pytest.mark.parametrize("table", ["recovery_cases", "recovery_assessments", "recovery_proposals"])
def test_corrupted_fact_digest_is_reported_and_never_repaired(recovery_source, table):
    info = recovery_source
    c = info["connection"]
    case, assessment, proposal = proposal_for(info)
    corrupt(c, table, "UPDATE main." + table + " SET fact_sha256=?", ("0" * 64,))
    before = recovery_rows(c)
    try:
        report = inspect_recovery_case(c, case.case_id)
    except ValueError:
        pass
    else:
        assert report["state"] == "HALTED_INTEGRITY" or report["integrity_issues"]
    assert recovery_rows(c) == before
    assert c.execute("SELECT COUNT(*) FROM main.recovery_dispatches").fetchone()[0] == 0


def test_case_source_identity_corruption_cannot_redirect_recovery(recovery_source):
    info = recovery_source
    c = info["connection"]
    case = case_for(info)
    corrupt(c, "recovery_cases", "UPDATE main.recovery_cases SET source_run_id='other_source'")
    with pytest.raises(ValueError):
        assess_recovery(c, case.case_id, boundary=info["boundary"])
    assert c.execute("SELECT COUNT(*) FROM main.recovery_dispatches").fetchone()[0] == 0


def test_recorded_assessment_cannot_ignore_later_source_state_change(recovery_source):
    info = recovery_source
    c = info["connection"]
    case = case_for(info)
    assessment = assess_and_record_recovery(c, case.case_id, boundary=info["boundary"])
    (info["source_workspace"] / "unexplained.txt").write_bytes(b"later state")
    with pytest.raises(ValueError):
        propose_recovery(c, case.case_id, assessment.assessment_id, info["registry"],
                         info["root"] / "recovery-assets", boundary=info["boundary"])
    assert c.execute("SELECT COUNT(*) FROM main.recovery_proposals").fetchone()[0] == 0


def test_rehashed_assessment_cannot_claim_success_without_dispatch(recovery_source):
    info = recovery_source
    c = info["connection"]
    case = case_for(info)
    assessment = assess_and_record_recovery(c, case.case_id, boundary=info["boundary"])
    value = assessment.data
    value["state"] = "RECOVERY_SUCCEEDED"
    text = canonical_json_bytes(value).decode("utf-8")
    corrupt(c, "recovery_assessments", "UPDATE main.recovery_assessments SET fact_json=?,fact_sha256=?",
            (text, hashlib.sha256(text.encode("utf-8")).hexdigest()))
    report = inspect_recovery_case(c, case.case_id)
    assert report["state"] == "HALTED_INTEGRITY"
    assert report["integrity_issues"]
    assert c.execute("SELECT COUNT(*) FROM main.recovery_dispatches").fetchone()[0] == 0


@pytest.mark.parametrize("reason", ["PRE_TOOL", "VALIDATION"])
def test_non_post_observation_after_pending_intent_cannot_authorize_adoption(recovery_source, reason):
    from axis_evo.storage import append_event
    info = recovery_source
    c = info["connection"]
    intent = c.execute("SELECT * FROM main.events WHERE run_id=? AND event_type='TOOL_INTENT' ORDER BY seq DESC LIMIT 1",
                       (info["source_run_id"],)).fetchone()
    pre = c.execute("SELECT payload_json FROM main.events WHERE run_id=? AND tool_call_id=? AND event_type='FILE_OBSERVED'",
                    (info["source_run_id"], intent["tool_call_id"])).fetchone()
    payload = json.loads(pre[0])
    payload["reason"] = reason
    append_event(c, info["source_run_id"], "FILE_OBSERVED", payload,
                 step_id=intent["step_id"], tool_call_id=intent["tool_call_id"])
    try:
        case = case_for(info)
    except ValueError:
        pass
    else:
        assessment = assess_recovery(c, case.case_id, boundary=info["boundary"])
        assert assessment["executable"] is False
        assert assessment["state"] == "HALTED_INTEGRITY"
    assert c.execute("SELECT COUNT(*) FROM main.recovery_dispatches").fetchone()[0] == 0
