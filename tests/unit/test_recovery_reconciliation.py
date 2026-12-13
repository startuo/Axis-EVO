"""Current exact state is evidence, never proof of the source tool's causality."""

import json
from pathlib import Path
import sys

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from recovery_harness import build_source, open_connection, registry, boundary
from axis_evo.checkpoint_manager import verify_checkpoint
from axis_evo.recovery_manager import assess_recovery, create_recovery_case
from axis_evo.recovery_storage import initialize_recovery_schema


def assess_source(tmp_path, mode):
    info = build_source(tmp_path / mode, source_mode=mode)
    c = open_connection(info)
    initialize_recovery_schema(c)
    case = create_recovery_case(c, info["source_run_id"], info["checkpoint_id"])
    assessment = assess_recovery(c, case.case_id, boundary=boundary(info))
    return info, c, case, assessment


def test_exact_after_state_can_be_adopted_without_inventing_source_result(tmp_path):
    info, c, case, assessment = assess_source(tmp_path, "crash_b")
    try:
        assert assessment["executable"] is True
        assert "POSTCONDITION_VERIFIED" in json.dumps(assessment)
        assert c.execute("SELECT COUNT(*) FROM main.events WHERE run_id=? AND event_type='TOOL_RESULT'",
                         (info["source_run_id"],)).fetchone()[0] == 1
        assert c.execute("SELECT status, ended_at FROM main.runs WHERE run_id=?",
                         (info["source_run_id"],)).fetchone()[:] == ("RUNNING", None)
        text = json.dumps(assessment)
        assert "ORIGINAL_TOOL_EXECUTED_SUCCESSFULLY" not in text
        assert "CONFIRMED_EXECUTED" not in text and "SAFE_TO_RETRY" not in text
        assert c.execute("SELECT COUNT(*) FROM main.runs").fetchone()[0] == 1
        assert c.execute("SELECT COUNT(*) FROM main.recovery_assessments").fetchone()[0] == 0
    finally:
        c.close()


@pytest.mark.parametrize("mode", ["before", "third_state", "extra_file"])
def test_before_third_or_extra_state_cannot_authorize_continuation(tmp_path, mode):
    info, c, case, assessment = assess_source(tmp_path, mode)
    try:
        assert assessment["executable"] is False
        assert c.execute("SELECT COUNT(*) FROM main.recovery_dispatches").fetchone()[0] == 0
        assert c.execute("SELECT COUNT(*) FROM main.runs").fetchone()[0] == 1
        assert "NOT_STARTED_VERIFIED" not in json.dumps(assessment)
        assert "CONFIRMED_NOT_EXECUTED" not in json.dumps(assessment)
    finally:
        c.close()


def test_valid_checkpoint_difference_is_not_checkpoint_corruption(tmp_path):
    info, c, case, assessment = assess_source(tmp_path, "crash_b")
    try:
        checkpoint = verify_checkpoint(c, info["checkpoint_id"], compare_workspace=True)
        assert not checkpoint["integrity_issues"]
        assert all(value["status"] == "VALID" for value in checkpoint["checks"].values())
        assert checkpoint["current_workspace_difference"]["status"] == "DIFFERENT"
        assert assessment["executable"] is True
    finally:
        c.close()


def test_assessment_requires_explicit_exclusive_boundary(tmp_path):
    info = build_source(tmp_path / "source")
    c = open_connection(info)
    initialize_recovery_schema(c)
    try:
        case = create_recovery_case(c, info["source_run_id"], info["checkpoint_id"])
        with pytest.raises((ValueError, TypeError)):
            assess_recovery(c, case.case_id, boundary=None)
        assert c.execute("SELECT COUNT(*) FROM main.recovery_dispatches").fetchone()[0] == 0
    finally:
        c.close()


def test_assessment_rejects_boundary_for_another_source_run(tmp_path):
    from axis_evo.recovery_manager import RecoveryBoundary
    info = build_source(tmp_path / "source")
    c = open_connection(info)
    initialize_recovery_schema(c)
    try:
        case = create_recovery_case(c, info["source_run_id"], info["checkpoint_id"])
        with pytest.raises(ValueError):
            assess_recovery(c, case.case_id, boundary=RecoveryBoundary("different_run", "test-only"))
    finally:
        c.close()
