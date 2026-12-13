"""Real governed evolution and production execution, plus bounded counterexamples."""

import base64
import json
from pathlib import Path
import sqlite3
import sys
from time import perf_counter_ns

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from fixtures import evolution_support as support

from axis_evo import skill_evolution as evo
from axis_evo.skill_trust import create_trust_assessment, get_trust_assessment


def _production_run(info, ref, label, outcome="pass"):
    from axis_evo.plugins import PluginRegistry
    from axis_evo.skill_planner import generate_skill_plan, execute_approved_skill_plan
    from axis_evo.tools import ReadFileTool, WriteFileTool, PatchFileTool
    root = info["root"] / label
    definition = support.suite_definition()["cases"][0]
    task = json.loads(json.dumps(definition["task_spec"]))
    task["acceptance"]["file_assertions"] = [{"path": "inventory.txt", "operator": "equals", "expected": "quantity=7\n"}]
    for path, encoded in definition["initial_files"].items():
        target = root / "seed" / path
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_bytes(base64.b64decode(encoded))
    support.write_json(root / "task.json", task)
    registry = PluginRegistry()
    for tool in (ReadFileTool(), WriteFileTool(), PatchFileTool()):
        registry.register(tool)
    ledger = root / "adapter-ledger.jsonl"
    proposal = generate_skill_plan(info["connection"], root / "task.json", ref, registry,
        support.PlanAdapter(support.CASE_IDS[0], outcome, ledger, info["connection"]))
    run = execute_approved_skill_plan(info["connection"], proposal.proposal_id, proposal.plan_sha256,
        root / "task.json", root / "workspace", registry, run_id=label)
    actual = {str(p.relative_to(run.workspace_path)).replace("\\", "/"): p.read_bytes()
              for p in Path(run.workspace_path).rglob("*") if p.is_file()}
    expected = {p: base64.b64decode(v) for p, v in definition["initial_files"].items()}
    expected.update({p: base64.b64decode(v) for p, v in definition["oracle"]["expected_files"].items()})
    return run, actual == expected, proposal


def _evidence(tmp_path, name, data):
    support.write_json(tmp_path / (name + ".json"), data)


def test_demo_a_complete_evolution_and_real_trusted_runner_execution(tmp_path):
    info = support.setup(tmp_path / "demo-a")
    c = info["connection"]
    try:
        old_run, old_oracle, _ = _production_run(info, info["reference"].ref, "historical-v1", "fail")
        assert old_run.status == "FAILED" and not old_oracle
        info["source_assessment"] = create_trust_assessment(c, info["reference"].ref)
        before = support.facts(c)
        cand = support.candidate(info, shadow=False)
        card = cand["card"]
        assert info["manager"].get_current_state(card.skill_id, card.skill_version) == "CANDIDATE"
        info["manager"].promote(card.skill_id, card.skill_version, "SHADOW")
        started = perf_counter_ns()
        evaluation = support.evaluate(info, cand, reference_outcomes={support.CASE_IDS[0]: "fail"})
        evaluation_ms = (perf_counter_ns() - started) / 1_000_000
        metrics = evaluation["comparison"].data["evaluation"]["metrics"]
        assert metrics["total_cases"] == metrics["eligible_cases"] == 5
        assert metrics["trial_count"] == metrics["oracle_trial_count"] == 10
        assert metrics["paired_improvement_count"] == 1 and metrics["paired_regression_count"] == 0
        assert metrics["oracle_verified_success_rate"] == {"numerator": 9, "denominator": 10}
        gate = evo.evaluate_evolution_gate(c, card.ref, evaluation["assessment"].data["assessment_id"])
        assert gate["eligible"] and gate["status"] == "ELIGIBLE_FOR_APPROVAL"
        promotion = evo.propose_skill_promotion(c, cand["case"].data["case_id"], card.ref,
            evaluation["assessment"].data["assessment_id"])
        evo.approve_skill_promotion(c, promotion.data["proposal_id"], promotion.fact_sha256)
        started = perf_counter_ns()
        event = evo.promote_evaluated_skill(c, promotion.data["proposal_id"], promotion.fact_sha256)
        promotion_ms = (perf_counter_ns() - started) / 1_000_000
        assert event.state == "TRUSTED"
        activation = evo.propose_skill_activation(c, card.ref)
        evo.approve_skill_activation(c, activation.data["activation_id"], activation.fact_sha256)
        evo.activate_approved_skill(c, activation.data["activation_id"], activation.fact_sha256)
        assert evo.resolve_preferred_skill(c, card.skill_id) == card.ref
        run, exact_bytes, plan = _production_run(info, card.ref, "trusted-v2")
        assert run.status == "COMPLETED" and exact_bytes
        after = support.facts(c)
        assert after["skill_versions"][0] == before["skill_versions"][0]
        assert next(r for r in after["runs"] if r["run_id"] == old_run.run_id) == before["runs"][0]
        assert [r for r in after["events"] if r["run_id"] == old_run.run_id] == before["events"]
        assert after["skill_promotion_receipts"] and len(after["skill_promotion_receipts"]) == 1
        oracle = support.IndependentSQLOracle(info["path"])
        audited = oracle.inspect()
        oracle.close()
        assert not audited["integrity_errors"]
        c.execute("PRAGMA query_only=ON")
        report = evo.inspect_skill_evolution(c, cand["case"].data["case_id"])
        c.execute("PRAGMA query_only=OFF")
        _evidence(tmp_path, "DemoA", {"metrics": metrics, "gate": gate, "audit": audited,
            "inspection": report, "historical_run": old_run.run_id, "new_run": run.run_id,
            "exact_production_plan_ref": plan.skill_ref.to_dict(), "new_workspace_oracle_passed": exact_bytes,
            "evaluation_latency_ms": evaluation_ms, "promotion_latency_ms": promotion_ms,
            "live_provider_calls": 0, "revision_model_calls": 0, "token_usage": None,
            "candidate_success": {"numerator": 5, "denominator": 5},
            "manual_approval_count": 5, "manual_approval_note": "Candidate, promotion, activation and two exact production plan submissions."})
    finally:
        c.close()


def test_demo_b_regression_cannot_reach_governed_trusted(tmp_path):
    info = support.setup(tmp_path / "demo-b")
    c = info["connection"]
    try:
        cand = support.candidate(info)
        evaluation = support.evaluate(info, cand, outcomes={support.CASE_IDS[2]: "fail"})
        assert evaluation["assessment"].data["recommendation"] == "REGRESSION_OBSERVED"
        gate = evo.evaluate_evolution_gate(c, cand["card"].ref, evaluation["assessment"].data["assessment_id"])
        assert not gate["eligible"] and gate["status"] == "REGRESSION_BLOCKED"
        before = support.facts(c)
        with pytest.raises(ValueError):
            evo.propose_skill_promotion(c, cand["case"].data["case_id"], cand["card"].ref,
                evaluation["assessment"].data["assessment_id"])
        with pytest.raises(ValueError):
            info["manager"].promote(cand["card"].skill_id, cand["card"].skill_version, "TRUSTED")
        assert support.facts(c) == before
        assert info["manager"].get_current_state(cand["card"].skill_id, cand["card"].skill_version) == "SHADOW"
        reference_run, reference_bytes, _ = _production_run(info, info["reference"].ref, "usable-reference-after-block")
        assert reference_run.status == "COMPLETED" and reference_bytes
        _evidence(tmp_path, "DemoB", {"gate": gate, "metrics": evaluation["comparison"].data["evaluation"]["metrics"],
            "candidate_state": "SHADOW", "persisted_facts_unchanged_after_rejections": True,
            "trusted_reference_run": reference_run.run_id, "trusted_reference_independent_oracle_passed": reference_bytes})
    finally:
        c.close()


@pytest.mark.parametrize("variant", ["four_cases", "unknown", "unsupported"])
def test_demo_c_incomplete_evidence_is_never_promotion_authority(tmp_path, variant):
    info = support.setup(tmp_path / variant, case_count=4 if variant == "four_cases" else 5)
    c = info["connection"]
    try:
        cand = support.candidate(info)
        outcomes = {} if variant == "four_cases" else {support.CASE_IDS[4]: variant}
        evaluation = support.evaluate(info, cand, outcomes=outcomes)
        gate = evo.evaluate_evolution_gate(c, cand["card"].ref, evaluation["assessment"].data["assessment_id"])
        assert not gate["eligible"]
        if variant == "four_cases":
            assert evaluation["assessment"].data["recommendation"] == "NO_REGRESSION_OBSERVED"
            assert gate["status"] == "INSUFFICIENT_COVERAGE"
        before = support.facts(c)
        with pytest.raises(ValueError):
            info["manager"].promote(cand["card"].skill_id, cand["card"].skill_version, "TRUSTED")
        assert support.facts(c) == before
        _evidence(tmp_path, "DemoC-" + variant, {"gate": gate, "recommendation": evaluation["assessment"].data["recommendation"],
            "metrics": evaluation["comparison"].data["evaluation"]["metrics"]})
    finally:
        c.close()


def test_demo_d_tool_failure_and_real_crash_b_do_not_prove_skill_defect(tmp_path):
    from trust_harness import run_tool_failure_demo, run_recovery_demo
    failure = run_tool_failure_demo(tmp_path / "tool-failure")
    recovery = run_recovery_demo(tmp_path / "crash-b")
    assert failure["history"]["runs"][0]["attribution"] == "INDETERMINATE"
    assert recovery["source_exit_code"] == 70 and recovery["source_facts_unchanged"]
    source = next(r for r in recovery["after"]["runs"] if r["run_id"] == recovery["source_run_id"])
    assert source["observed_outcome"] == "EXECUTION_OUTCOME_UNKNOWN" and source["attribution"] == "INDETERMINATE"
    assert recovery["after"]["denominators"]["business_tasks"] == 1
    assert not failure["lifecycle_changed"] and not recovery["lifecycle_changed"]
    c = sqlite3.connect(recovery["database"], isolation_level=None)
    c.row_factory = sqlite3.Row
    c.execute("PRAGMA foreign_keys=ON")
    try:
        evo.initialize_skill_evolution_schema(c)
        from axis_evo.skill_card import SkillRef
        from axis_evo.skill_manager import SkillManager
        ref = SkillRef(**recovery["before"]["skill_ref"])
        historical_assessment = get_trust_assessment(c, recovery["assessment_id"])
        current_assessment = create_trust_assessment(c, ref)
        info = {"connection": c, "reference": SkillManager(c).get_version(ref.skill_id, ref.skill_version),
            "source_assessment": current_assessment}
        before = support.facts(c)
        revision = support.candidate(info, approve=False)
        after = support.facts(c)
        assert after["skill_versions"] == before["skill_versions"]
        assert after["skill_revision_approvals"] == after["skill_evolution_candidates"] == []
        assert after["runs"] == before["runs"] and after["events"] == before["events"]
        assert get_trust_assessment(c, recovery["assessment_id"]).fact_json == historical_assessment.fact_json
        _evidence(tmp_path, "DemoD", {"tool_failure": failure, "crash_b": recovery,
            "revision_id": revision["revision"].data["revision_id"], "candidate_creation_approved": False,
            "historical_assessment_unchanged": True, "new_current_assessment_id": current_assessment.data["assessment_id"],
            "evidence_note": "Reliability review is caller requested; UNKNOWN is not a proven Skill defect."})
    finally:
        c.close()


def test_demo_e_explicit_routing_rollback_preserves_pinned_old_run(tmp_path):
    info = support.setup(tmp_path / "demo-e")
    c = info["connection"]
    try:
        old_run, old_oracle, old_plan = _production_run(info, info["reference"].ref, "pinned-v1")
        assert old_run.status == "COMPLETED" and old_oracle
        info["source_assessment"] = create_trust_assessment(c, info["reference"].ref)
        cand = support.candidate(info)
        evaluation = support.evaluate(info, cand)
        promotion = evo.propose_skill_promotion(c, cand["case"].data["case_id"], cand["card"].ref,
            evaluation["assessment"].data["assessment_id"])
        evo.approve_skill_promotion(c, promotion.data["proposal_id"], promotion.fact_sha256)
        evo.promote_evaluated_skill(c, promotion.data["proposal_id"], promotion.fact_sha256)
        before = support.facts(c)
        selected = evo.propose_skill_activation(c, cand["card"].ref)
        evo.approve_skill_activation(c, selected.data["activation_id"], selected.fact_sha256)
        event = evo.activate_approved_skill(c, selected.data["activation_id"], selected.fact_sha256)
        assert evo.resolve_preferred_skill(c, cand["card"].skill_id) == cand["card"].ref
        rollback = evo.propose_skill_activation(c, info["reference"].ref,
            expected_previous_event_id=event.data["activation_id"], reason="Explicit routing rollback to old trusted version")
        evo.approve_skill_activation(c, rollback.data["activation_id"], rollback.fact_sha256)
        evo.activate_approved_skill(c, rollback.data["activation_id"], rollback.fact_sha256)
        assert evo.resolve_preferred_skill(c, cand["card"].skill_id) == info["reference"].ref
        after = support.facts(c)
        for table, rows in before.items():
            if not table.startswith("skill_activation_"):
                assert after[table] == rows, table
        assert old_plan.skill_ref == info["reference"].ref
        assert info["manager"].get_current_state(cand["card"].skill_id, cand["card"].skill_version) == "TRUSTED"
        oracle = support.IndependentSQLOracle(info["path"])
        audit = oracle.inspect()
        oracle.close()
        assert not audit["integrity_errors"]
        assert audit["preferred"][cand["card"].skill_id] == info["reference"].ref.to_dict()
        _evidence(tmp_path, "DemoE", {"audit": audit, "pinned_run": old_run.run_id,
            "pinned_skill_ref": old_plan.skill_ref.to_dict(), "old_facts_unchanged": True,
            "selected_version_sequence": [2, 1], "candidate_state_after_routing_rollback": "TRUSTED",
            "manual_approval_count": 5, "manual_approval_note": "Candidate, promotion, two activation submissions and the old production Plan digest submission."})
    finally:
        c.close()
