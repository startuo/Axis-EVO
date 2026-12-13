"""Private activation tests: exact approval, routing history, ABA and races."""

from concurrent.futures import ThreadPoolExecutor
import json
from threading import Barrier

import pytest

from fixtures import evolution_support as support
from axis_evo.skill_card import SkillRef
from axis_evo.shadow_evaluation import reserve_shadow_trial
from axis_evo.skill_evolution import (
    activate_approved_skill, approve_skill_activation, approve_skill_promotion,
    inspect_skill_evolution, promote_evaluated_skill, propose_skill_activation,
    resolve_preferred_skill,
)
from axis_evo.storage import connect_database
from axis_evo.skill_trust_storage import get_shadow_trial


@pytest.fixture
def promoted(tmp_path):
    info = support.qualified(tmp_path / "activation")
    connection, proposal = info["connection"], info["promotion"]
    approve_skill_promotion(connection, proposal.data["proposal_id"], proposal.fact_sha256)
    promote_evaluated_skill(connection, proposal.data["proposal_id"], proposal.fact_sha256)
    try:
        yield info
    finally:
        connection.close()


def approved_activation(info, ref, previous=None, reason="Explicit test selection"):
    connection = info["connection"]
    proposal = propose_skill_activation(connection, ref, expected_previous_event_id=previous, reason=reason)
    approve_skill_activation(connection, proposal.data["activation_id"], proposal.fact_sha256)
    return proposal


def activate(info, ref, previous=None, reason="Explicit test selection"):
    proposal = approved_activation(info, ref, previous, reason)
    return activate_approved_skill(info["connection"], proposal.data["activation_id"], proposal.fact_sha256)


def activation_rows(connection):
    return [dict(row) for row in connection.execute(
        "SELECT * FROM main.skill_activation_events ORDER BY skill_id,activation_seq")]


def test_promotion_does_not_implicitly_activate_highest_version(promoted):
    info = promoted
    before = support.facts(info["connection"])
    assert info["manager"].get_current_state(info["card"].skill_id, info["card"].skill_version) == "TRUSTED"
    assert resolve_preferred_skill(info["connection"], info["reference"].skill_id) is None
    assert not before["skill_activation_events"]
    assert support.facts(info["connection"]) == before


def test_explicit_activation_and_routing_rollback_preserve_all_old_facts(promoted):
    info, connection = promoted, promoted["connection"]
    before = support.facts(connection)
    selected = activate(info, info["card"].ref)
    assert resolve_preferred_skill(connection, info["reference"].skill_id) == info["card"].ref
    rollback = activate(info, info["reference"].ref, selected.data["activation_id"], "Explicit routing rollback")
    assert resolve_preferred_skill(connection, info["reference"].skill_id) == info["reference"].ref
    rows = activation_rows(connection)
    assert [r["activation_seq"] for r in rows] == [1, 2]
    assert [r["skill_version"] for r in rows] == [2, 1]
    assert rollback.data["activation_id"] != selected.data["activation_id"]
    after = support.facts(connection)
    for table, facts in before.items():
        if not table.startswith("skill_activation_"):
            assert after[table] == facts, table
    assert info["manager"].get_current_state(info["card"].skill_id, info["card"].skill_version) == "TRUSTED"


def test_bootstrap_trusted_version_can_be_selected_without_fabricated_promotion_receipt(tmp_path):
    info = support.setup(tmp_path / "bootstrap")
    connection = info["connection"]
    try:
        activate(info, info["reference"].ref)
        assert resolve_preferred_skill(connection, info["reference"].skill_id) == info["reference"].ref
        assert connection.execute("SELECT COUNT(*) FROM main.skill_promotion_receipts").fetchone()[0] == 0
        assert len(activation_rows(connection)) == 1
    finally:
        connection.close()


@pytest.mark.parametrize("shadow", [False, True])
def test_nontrusted_version_cannot_be_proposed_or_selected(tmp_path, shadow):
    info = support.setup(tmp_path / "nontrusted")
    connection = info["connection"]
    try:
        cand = support.candidate(info, shadow=shadow)
        before = support.facts(connection)
        with pytest.raises(ValueError):
            propose_skill_activation(connection, cand["card"].ref)
        assert resolve_preferred_skill(connection, cand["card"].skill_id) is None
        assert support.facts(connection) == before
    finally:
        connection.close()


def test_nonexistent_version_and_nonexact_reference_cannot_be_activated(promoted):
    connection = promoted["connection"]
    before = support.facts(connection)
    for ref in (SkillRef(promoted["reference"].skill_id, 999), promoted["card"].ref.to_dict()):
        with pytest.raises((ValueError, TypeError, KeyError)):
            propose_skill_activation(connection, ref)
    assert support.facts(connection) == before


@pytest.mark.parametrize("bad_digest", ["0" * 64, "A" * 64, "", None, True])
def test_activation_requires_exact_digest_and_separate_approval(promoted, bad_digest):
    connection = promoted["connection"]
    proposal = propose_skill_activation(connection, promoted["card"].ref)
    before = support.facts(connection)
    with pytest.raises((ValueError, TypeError)):
        approve_skill_activation(connection, proposal.data["activation_id"], bad_digest)
    with pytest.raises(ValueError):
        activate_approved_skill(connection, proposal.data["activation_id"], proposal.fact_sha256)
    assert support.facts(connection) == before
    assert not activation_rows(connection)


def test_activation_approval_and_event_are_not_replayable(promoted):
    connection = promoted["connection"]
    proposal = approved_activation(promoted, promoted["card"].ref)
    before = support.facts(connection)
    with pytest.raises(ValueError):
        approve_skill_activation(connection, proposal.data["activation_id"], proposal.fact_sha256)
    assert support.facts(connection) == before
    activate_approved_skill(connection, proposal.data["activation_id"], proposal.fact_sha256)
    before = support.facts(connection)
    with pytest.raises(ValueError):
        activate_approved_skill(connection, proposal.data["activation_id"], proposal.fact_sha256)
    assert len(activation_rows(connection)) == 1
    assert support.facts(connection) == before


def test_another_activation_digest_cannot_authorize_a_different_version(promoted):
    connection = promoted["connection"]
    candidate = propose_skill_activation(connection, promoted["card"].ref)
    reference = propose_skill_activation(connection, promoted["reference"].ref)
    approve_skill_activation(connection, candidate.data["activation_id"], candidate.fact_sha256)
    before = support.facts(connection)
    with pytest.raises(ValueError):
        activate_approved_skill(connection, reference.data["activation_id"], candidate.fact_sha256)
    assert support.facts(connection) == before


def test_default_none_explicitly_declares_no_previous_activation(promoted):
    connection = promoted["connection"]
    activate(promoted, promoted["reference"].ref)
    before = support.facts(connection)
    with pytest.raises(ValueError):
        propose_skill_activation(connection, promoted["card"].ref)
    with pytest.raises(ValueError):
        propose_skill_activation(connection, promoted["card"].ref, expected_previous_event_id="nonexistent-event")
    assert support.facts(connection) == before


def test_stale_approved_activation_is_rejected_after_a_b_a_even_when_version_matches(promoted):
    connection = promoted["connection"]
    a1 = activate(promoted, promoted["reference"].ref)
    old = approved_activation(promoted, promoted["card"].ref, a1.data["activation_id"])
    b = activate(promoted, promoted["card"].ref, a1.data["activation_id"])
    a2 = activate(promoted, promoted["reference"].ref, b.data["activation_id"])
    assert a1.data["activation_id"] != a2.data["activation_id"]
    assert resolve_preferred_skill(connection, promoted["reference"].skill_id) == promoted["reference"].ref
    before = support.facts(connection)
    with pytest.raises(ValueError):
        activate_approved_skill(connection, old.data["activation_id"], old.fact_sha256)
    assert [r["activation_seq"] for r in activation_rows(connection)] == [1, 2, 3]
    assert support.facts(connection) == before


def test_two_independent_activation_writers_publish_one_selection(promoted):
    connection = promoted["connection"]
    proposals = [approved_activation(promoted, ref) for ref in (promoted["reference"].ref, promoted["card"].ref)]
    before = support.facts(connection)
    barrier = Barrier(2)
    def writer(proposal):
        other = connect_database(promoted["path"])
        try:
            barrier.wait(timeout=15)
            try:
                event = activate_approved_skill(other, proposal.data["activation_id"], proposal.fact_sha256)
                return "committed", event.data["activation_id"]
            except ValueError:
                return "rejected", proposal.data["activation_id"]
        finally:
            other.close()
    with ThreadPoolExecutor(max_workers=2) as executor:
        outcomes = list(executor.map(writer, proposals))
    assert sorted(status for status, _ in outcomes) == ["committed", "rejected"]
    rows = activation_rows(connection)
    assert len(rows) == 1 and rows[0]["activation_seq"] == 1
    assert rows[0]["activation_id"] == next(identity for status, identity in outcomes if status == "committed")
    selected = resolve_preferred_skill(connection, promoted["reference"].skill_id)
    assert selected == SkillRef(rows[0]["skill_id"], rows[0]["skill_version"])
    after = support.facts(connection)
    for table, facts in before.items():
        if table != "skill_activation_events":
            assert after[table] == facts, table


def test_query_only_resolver_and_inspection_do_not_append_or_choose_newer_version(promoted):
    connection = promoted["connection"]
    activate(promoted, promoted["reference"].ref)
    before = support.facts(connection)
    connection.execute("PRAGMA query_only=ON")
    assert resolve_preferred_skill(connection, promoted["reference"].skill_id) == promoted["reference"].ref
    report = inspect_skill_evolution(connection, promoted["case"].data["case_id"])
    assert report["integrity_issues"] == []
    assert connection.execute("PRAGMA query_only").fetchone()[0] == 1
    assert not connection.in_transaction
    assert support.facts(connection) == before


def test_rehashed_activation_event_cannot_forge_a_preferred_version(promoted):
    connection = promoted["connection"]
    event = activate(promoted, promoted["card"].ref)
    row = activation_rows(connection)[0]
    value = json.loads(row["fact_json"])
    value["skill_version"] = promoted["reference"].skill_version
    trigger_name = "skill_activation_events_no_update"
    trigger = connection.execute("SELECT sql FROM main.sqlite_master WHERE name=?", (trigger_name,)).fetchone()[0]
    connection.execute('DROP TRIGGER "' + trigger_name + '"')
    try:
        connection.execute("UPDATE main.skill_activation_events SET skill_version=?,fact_json=?,fact_sha256=? WHERE activation_id=?",
            (value["skill_version"], support.canonical(value).decode("utf-8"), support.sha(support.canonical(value)),
             event.data["activation_id"]))
    finally:
        connection.execute(trigger)
    before = support.facts(connection)
    with pytest.raises(ValueError):
        resolve_preferred_skill(connection, promoted["reference"].skill_id)
    assert support.facts(connection) == before


def test_legal_unknown_append_preserves_historical_receipt_without_implicit_revocation(promoted):
    connection = promoted["connection"]
    selected = activate(promoted, promoted["card"].ref)
    before = support.facts(connection)
    original_proposal = before["skill_promotion_proposals"]
    original_receipt = before["skill_promotion_receipts"]
    unknown = reserve_shadow_trial(connection, support.SUITE_ID, support.CASE_IDS[0],
        promoted["card"].ref, support.PlanAdapter.adapter_name, support.PlanAdapter.model_id,
        planning_parameters={"temperature": 0})
    after_append = support.facts(connection)
    assert get_shadow_trial(connection, unknown.data["trial_id"])["outcome"] == "TRIAL_OUTCOME_UNKNOWN"
    assert resolve_preferred_skill(connection, promoted["card"].skill_id) == promoted["card"].ref
    report = inspect_skill_evolution(connection, promoted["case"].data["case_id"])
    assert report["integrity_issues"] == []
    assert support.facts(connection) == after_append
    assert after_append["skill_promotion_proposals"] == original_proposal
    assert after_append["skill_promotion_receipts"] == original_receipt
    # New routing decisions use the valid historical receipt and current
    # TRUSTED state. Automatic quarantine or re-running the SHADOW gate is
    # deliberately outside this milestone's activation contract.
    rollback = activate(promoted, promoted["reference"].ref, selected.data["activation_id"])
    activate(promoted, promoted["card"].ref, rollback.data["activation_id"])
    assert resolve_preferred_skill(connection, promoted["card"].skill_id) == promoted["card"].ref
    after = support.facts(connection)
    for table, rows in after_append.items():
        if not table.startswith("skill_activation_"):
            assert after[table] == rows, table
    assert [row["activation_seq"] for row in activation_rows(connection)] == [1, 2, 3]


@pytest.mark.parametrize("corruption", ["pinned_trial_unknown", "promotion_receipt", "promotion_approval"])
def test_historical_receipt_validation_never_treats_corruption_as_unknown_or_eligibility(promoted, corruption):
    connection = promoted["connection"]
    selected = activate(promoted, promoted["card"].ref)
    if corruption == "pinned_trial_unknown":
        table, key, identity = "shadow_trial_results", "trial_id", promoted["candidate_trials"][0]["trial_id"]
    else:
        table = "skill_promotion_receipts" if corruption == "promotion_receipt" else "skill_promotion_approvals"
        key, identity = "proposal_id", promoted["promotion"].data["proposal_id"]
    row = connection.execute(f'SELECT fact_json FROM main."{table}" WHERE "{key}"=?', (identity,)).fetchone()
    value = json.loads(row["fact_json"])
    if corruption == "pinned_trial_unknown":
        value["evaluation"]["outcome"] = "TRIAL_OUTCOME_UNKNOWN"
    elif corruption == "promotion_receipt":
        value["gate_manifest_sha256"] = "0" * 64
    else:
        value["approved_sha256"] = "0" * 64
    trigger_name = table + "_no_update"
    trigger = connection.execute("SELECT sql FROM main.sqlite_master WHERE name=?", (trigger_name,)).fetchone()[0]
    connection.execute('DROP TRIGGER "' + trigger_name + '"')
    try:
        connection.execute(f'UPDATE main."{table}" SET fact_json=?,fact_sha256=? WHERE "{key}"=?',
            (support.canonical(value).decode("utf-8"), support.sha(support.canonical(value)), identity))
    finally:
        connection.execute(trigger)
    before = support.facts(connection)
    with pytest.raises(ValueError):
        resolve_preferred_skill(connection, promoted["card"].skill_id)
    with pytest.raises(ValueError):
        propose_skill_activation(connection, promoted["card"].ref,
            expected_previous_event_id=selected.data["activation_id"])
    report = inspect_skill_evolution(connection, promoted["case"].data["case_id"])
    assert report["integrity_issues"]
    assert support.facts(connection) == before
