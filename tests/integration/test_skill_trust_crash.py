"""Real hard-exit Trust prefixes, independently reopened by the parent."""

from pathlib import Path
import sys

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from trust_harness import EXIT_CODE, run_trial_fault, run_recovery_demo, run_source_integrity_fault, run_tool_failure_demo


@pytest.mark.parametrize("fault,intents,results,calls,assessments", [
    ("T0", 1, 1, 1, 1),
    ("T1", 0, 0, 0, 0),
    ("T2", 1, 0, 0, 0),
    ("T3", 1, 0, 1, 0),
    ("T4", 1, 1, 1, 0),
    ("T5", 1, 1, 1, 0),
    ("T6", 1, 1, 1, 1),
])
def test_real_trial_commit_boundaries_preserve_unknown_and_no_replay(tmp_path, fault, intents, results, calls, assessments):
    value = run_trial_fault(tmp_path / fault, fault)
    assert value["process_exit_code"] == (0 if fault == "T0" else EXIT_CODE), value["worker_stderr"]
    assert value["record_counts"]["shadow_trial_intents"] == intents
    assert value["record_counts"]["shadow_trial_results"] == results
    assert value["model_call_count"] == calls
    assert value["duplicate_calls"] == 0
    assert not any(call["in_transaction"] for call in value["model_ledger"])
    assert value["unauthorized_tool_execution_count"] == 0
    assert value["production_run_count"] == value["production_event_count"] == 0
    assert not value["lifecycle_changed"]
    assert value["trial_identity_reused"] is (False if intents else None)
    if fault != "T0":
        boundary = value["boundary"]
        assert boundary["fault"] == fault and boundary["exit_code"] == EXIT_CODE
        assert boundary["visible_rows_in_worker"] == 1
        assert boundary["phase"] == ("before" if fault in ("T1", "T3", "T5") else "after")
        assert boundary["in_transaction"] is (fault in ("T1", "T3", "T5"))
    if intents:
        report = value["trial_reports"][0]
        assert report["outcome"] == ("SIMULATED_PASS" if results else "TRIAL_OUTCOME_UNKNOWN")
        assert (report["result_sha256"] is not None) == bool(results)
    assert value["record_counts"]["skill_trust_assessments"] == assessments
    assert value["record_counts"]["skill_trust_evidence_refs"] == 0
    assert value["recommendation"] == ("INSUFFICIENT_EVIDENCE" if assessments else None)
    assert value["duplicate_trial_result_count"] == 0
    assert all(not r["integrity_issues"] for r in value["trust_reports"])


def test_real_crash_b_recovery_success_keeps_source_unknown_and_one_task_denominator(tmp_path):
    value = run_recovery_demo(tmp_path / "recovery")
    assert value["source_exit_code"] == 70
    assert value["source_facts_unchanged"] and value["assessment_unchanged"]
    assert "EXECUTION_RESULT_UNKNOWN" in value["source_observations"]
    assert value["child_status"] == "COMPLETED" and value["recovery"]["state"] == "RECOVERY_SUCCEEDED"
    assert not value["lifecycle_changed"]
    assert not value["before"]["integrity_issues"] and not value["after"]["integrity_issues"]
    source = next(r for r in value["after"]["runs"] if r["run_id"] == value["source_run_id"])
    assert source["observed_outcome"] == "EXECUTION_OUTCOME_UNKNOWN"
    assert source["attribution"] == "INDETERMINATE"
    assert next(r for r in value["after"]["runs"] if r["run_id"] == value["child_run_id"])["observed_outcome"] == "VERIFIED_TASK_SUCCESS"
    assert value["after"]["recovery_lineages"][0]["source_execution_outcome"] == "UNKNOWN"
    assert value["after"]["recovery_lineages"][0]["recovery_outcome"] == "VERIFIED_SUCCESS"
    assert value["after"]["denominators"] == {"historical_runs": 2, "recovery_lineages": 1,
        "business_tasks": 1, "verified_business_task_successes": 1}
    assert value["trust_inspection"]["freshness"] == "NEW_EVIDENCE_AVAILABLE"
    assert value["trust_inspection"]["recommendation"] == "REVIEW_REQUIRED"
    assert not value["trust_inspection"]["integrity_issues"]


def test_source_integrity_mismatch_blocks_new_attribution_and_preserves_lifecycle(tmp_path):
    value = run_source_integrity_fault(tmp_path / "T11")
    assert value["inspection_rejection"] is not None
    assert value["trust_inspection"]["recommendation"] == "INTEGRITY_BLOCKED"
    assert value["trust_inspection"]["integrity_issues"]
    assert value["new_assessment_count"] == value["model_call_count"] == 0
    assert not value["lifecycle_changed"]


def test_correct_skill_with_reported_tool_failure_is_not_blamea_skill_defect(tmp_path):
    value = run_tool_failure_demo(tmp_path / "tool-failure")
    assert value["run_status"] == "FAILED"
    assert value["model_call_count"] == 1 and len(value["tool_ledger"]) == 1
    assert not value["tool_ledger"][0]["in_transaction"]
    assert value["file_bytes_unchanged"] and not value["lifecycle_changed"]
    assert not value["history"]["integrity_issues"]
    run = value["history"]["runs"][0]
    assert run["observed_outcome"] == "TOOL_EXECUTION_FAILURE"
    assert run["attribution"] == "INDETERMINATE"
    assert value["recommendation"] == "REVIEW_REQUIRED"
