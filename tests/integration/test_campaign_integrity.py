"""Prospective Gate v2 adversarial matrix against actual persistent Core facts."""
from concurrent.futures import ThreadPoolExecutor
from copy import deepcopy
import json
import sqlite3
from threading import Barrier

import pytest

from test_evaluation_campaign import scenario, campaign, Adapter, promote
from fixtures import evolution_support as support
from axis_evo import skill_evolution as evo
from axis_evo.evaluation_campaign import POLICY_ID, execute_evaluation_campaign, seal_evaluation_campaign, inspect_evaluation_campaign
from axis_evo.evaluation_campaign_adapter import bind_campaign_adapter, describe_campaign_transport
from axis_evo.planning_adapter import PlanningResponse, OpenAICompatiblePlanningAdapter
from axis_evo.shadow_evaluation import reserve_shadow_trial, record_shadow_trial_result, _intent
from axis_evo.skill_card import SkillRef
from axis_evo.skill_trust import create_trust_assessment
from axis_evo.storage import connect_database
from axis_evo.hashing import canonical_json_bytes
from axis_evo.skill_evolution_storage import digest


def evaluate(info, cand, adapter=None):
    manifest = campaign(info, cand)
    adapter = adapter or Adapter(info['connection'])
    receipt = execute_evaluation_campaign(info['connection'], manifest.data['campaign_id'],
        bind_campaign_adapter(adapter, manifest.data['profile']))
    return manifest, receipt, adapter


def rewrite(connection, table, identity, mutate):
    key = 'policy_id' if table == 'evaluation_policy_scopes' else 'campaign_id'
    row = connection.execute(f'SELECT fact_json FROM main.{table} WHERE {key}=?', (identity,)).fetchone()
    data = json.loads(row[0])
    mutate(data)
    trigger = connection.execute('SELECT sql FROM main.sqlite_master WHERE name=?', (table + '_no_update',)).fetchone()[0]
    connection.execute('DROP TRIGGER ' + table + '_no_update')
    try:
        scalar = ('comparison_id=?,assessment_id=?,' if table == 'evaluation_campaign_receipts' else '')
        values = (data['comparison_id'], data['assessment_id']) if scalar else ()
        connection.execute(f'UPDATE main.{table} SET {scalar}fact_json=?,fact_sha256=? WHERE {key}=?',
                           values + (canonical_json_bytes(data).decode(), digest(data), identity))
    finally:
        connection.execute(trigger)


@pytest.mark.parametrize('field', ['suite_sha256', 'reference_card_sha256', 'historical_context_sha256', 'policy_sha256'])
def test_campaign_rehashed_identity_corruption_blocks_before_model_call(scenario, field):
    info, c = scenario, scenario['connection']
    cand = support.candidate(info)
    manifest = campaign(info, cand)
    rewrite(c, 'evaluation_campaigns', manifest.data['campaign_id'], lambda d: d.__setitem__(field, '0' * 64))
    adapter = Adapter(c)
    with pytest.raises(ValueError):
        execute_evaluation_campaign(c, manifest.data['campaign_id'], bind_campaign_adapter(adapter, manifest.data['profile']))
    assert not adapter.calls
    assert c.execute('SELECT count(*) FROM evaluation_dispatches').fetchone()[0] == 0


def test_mixed_role_manifest_is_not_a_new_comparison(scenario):
    info, c = scenario, scenario['connection']
    cand = support.candidate(info)
    manifest = campaign(info, cand)
    rewrite(c, 'evaluation_campaigns', manifest.data['campaign_id'],
            lambda d: d['slots'][0].__setitem__('role', 'candidate'))
    with pytest.raises(ValueError):
        inspect_evaluation_campaign(c, manifest.data['campaign_id'])
    assert not evo.evaluate_evolution_gate(c, cand['card'].ref, 'missing', POLICY_ID)['eligible']


@pytest.mark.parametrize('field,value', [('profile_revision', 2), ('config_sha256', 'b' * 64), ('profile_id', 'another-profile')])
def test_profile_revision_and_configuration_mismatch_reject_before_claim(scenario, field, value):
    info, c = scenario, scenario['connection']
    manifest = campaign(info, support.candidate(info))
    changed = manifest.data['profile']
    changed[field] = value
    adapter = Adapter(c)
    with pytest.raises(ValueError):
        execute_evaluation_campaign(c, manifest.data['campaign_id'], bind_campaign_adapter(adapter, changed))
    assert not adapter.calls
    assert c.execute('SELECT count(*) FROM evaluation_dispatches').fetchone()[0] == 0


@pytest.mark.parametrize('field,value', [('endpoint', 'https://different.invalid/chat/completions'), ('timeout_seconds', 31)])
def test_actual_network_configuration_must_match_declared_projection(field, value):
    from axis_evo.evaluation_campaign import _profile
    adapter = OpenAICompatiblePlanningAdapter('https://expected.invalid/chat/completions', 'test-model')
    transport = describe_campaign_transport(adapter)
    profile = {'adapter_name': adapter.adapter_name, 'model_id': adapter.model_id, 'profile_id': 'declared',
        'profile_revision': 1, 'config_sha256': 'a' * 64,
        'effective_parameters': {'model': adapter.model_id, 'stream': False, 'n': 1}, 'transport': transport}
    different = {'endpoint': adapter.endpoint, 'timeout_seconds': adapter.timeout_seconds}
    different[field] = value
    other = OpenAICompatiblePlanningAdapter(different['endpoint'], 'test-model', timeout_seconds=different['timeout_seconds'])
    with pytest.raises(ValueError, match='configuration changed'):
        bind_campaign_adapter(other, profile)


def test_extra_attempt_is_retained_and_blocks_instead_of_being_filtered(scenario):
    info, c = scenario, scenario['connection']
    cand = support.candidate(info)
    manifest, result, _ = evaluate(info, cand)
    reserve_shadow_trial(c, manifest.data['suite_id'], manifest.data['case_ids'][0], cand['card'].ref,
                         Adapter.adapter_name, Adapter.model_id)
    gate = evo.evaluate_evolution_gate(c, cand['card'].ref, result.data['assessment_id'], POLICY_ID)
    assert not gate['eligible'] and 'TRIAL_CENSUS_MISMATCH' in gate['reasons']
    assert c.execute('SELECT count(*) FROM shadow_trial_intents').fetchone()[0] == 11


def test_pending_unknown_cannot_be_replayed_or_laundered_after_sealing(scenario):
    info, c = scenario, scenario['connection']
    cand = support.candidate(info)
    manifest = campaign(info, cand)
    class Interrupted(Adapter):
        def plan(self, request):
            self.calls.append(request)
            raise RuntimeError('Controller interrupted after durable claim')
    adapter = Interrupted(c)
    bound = bind_campaign_adapter(adapter, manifest.data['profile'])
    with pytest.raises(RuntimeError):
        execute_evaluation_campaign(c, manifest.data['campaign_id'], bound)
    sealed = seal_evaluation_campaign(c, manifest.data['campaign_id'])
    report = inspect_evaluation_campaign(c, manifest.data['campaign_id'])
    assert report['unknownCount'] == 10 and report['dispatchClaimCount'] == 1
    assert not evo.evaluate_evolution_gate(c, cand['card'].ref, sealed.data['assessment_id'], POLICY_ID)['eligible']
    with pytest.raises(ValueError):
        execute_evaluation_campaign(c, manifest.data['campaign_id'], bound)
    assert len(adapter.calls) == 1
    slot = manifest.data['slots'][0]
    record_shadow_trial_result(c, slot['trial_id'], PlanningResponse(support.plan_text(slot['case_id']),
                               Adapter.adapter_name, Adapter.model_id))
    with pytest.raises(ValueError, match='sealed|Sealed'):
        inspect_evaluation_campaign(c, manifest.data['campaign_id'])
    assert not evo.evaluate_evolution_gate(c, cand['card'].ref, sealed.data['assessment_id'], POLICY_ID)['eligible']


def test_failed_candidate_retains_all_trials_and_has_no_promotion(scenario):
    info, c = scenario, scenario['connection']
    cand = support.candidate(info)
    class Regression(Adapter):
        def plan(self, request):
            value = json.loads(request)
            if value['skill_card']['skill_version'] > 1:
                self.calls.append(request)
                return PlanningResponse(support.plan_text(value['task_spec']['task_id'], 'fail'), self.adapter_name, self.model_id)
            return super().plan(request)
    _, result, adapter = evaluate(info, cand, Regression(c))
    gate = evo.evaluate_evolution_gate(c, cand['card'].ref, result.data['assessment_id'], POLICY_ID)
    assert not gate['eligible'] and 'REGRESSION_BLOCKED' in gate['reasons']
    assert len(adapter.calls) == 10
    assert c.execute('SELECT count(*) FROM shadow_trial_results').fetchone()[0] == 10
    assert c.execute('SELECT count(*) FROM skill_promotion_receipts').fetchone()[0] == 0


def test_replacement_assessment_cannot_replace_first_terminal_assessment(scenario):
    info, c = scenario, scenario['connection']
    cand = support.candidate(info)
    _, receipt, _ = evaluate(info, cand)
    later = create_trust_assessment(c, cand['card'].ref, comparison_id=receipt.data['comparison_id'])
    assert later.data['assessment_id'] != receipt.data['assessment_id']
    assert not evo.evaluate_evolution_gate(c, cand['card'].ref, later.data['assessment_id'], POLICY_ID)['eligible']


def test_rehashed_receipt_cannot_replace_the_first_sealed_unknown_census(scenario):
    from axis_evo.evaluation_campaign import _claim, _campaign, _trial_summary
    from axis_evo.skill_trust import create_skill_comparison
    info, c = scenario, scenario['connection']
    cand = support.candidate(info)
    manifest = campaign(info, cand)
    class Interrupted(Adapter):
        def plan(self, request):
            raise RuntimeError('Interrupted after the first prospective submission')
    with pytest.raises(RuntimeError):
        execute_evaluation_campaign(c, manifest.data['campaign_id'], bind_campaign_adapter(Interrupted(c), manifest.data['profile']))
    current = _campaign(c, manifest.data['campaign_id'])
    for slot in current.data['slots'][1:]:
        intent = _intent(c, slot['trial_id'])
        _claim(c, current, 'TRIAL', slot['trial_id'], intent_sha256=intent.fact_sha256,
               request_sha256=intent.data['request_sha256'])
    sealed = seal_evaluation_campaign(c, current.data['campaign_id'])
    assert all(row['result_sha256'] is None for row in sealed.data['trial_census'])
    for slot in current.data['slots']:
        record_shadow_trial_result(c, slot['trial_id'], PlanningResponse(support.plan_text(slot['case_id']),
            Adapter.adapter_name, Adapter.model_id))
    d = current.data
    pairs = [{'case_id': case_id, **{role + '_trial_id': next(s['trial_id'] for s in d['slots']
        if s['case_id'] == case_id and s['role'] == role) for role in ('reference', 'candidate')}} for case_id in d['case_ids']]
    comparison = create_skill_comparison(c, info['reference'].ref, cand['card'].ref, d['suite_id'], trial_pairs=pairs)
    assessment = create_trust_assessment(c, cand['card'].ref, comparison_id=comparison.data['comparison_id'])
    census = [_trial_summary(c, s['trial_id'], s['case_id'], s['role']) for s in d['slots']]
    # Simulate replacement of a single stored receipt plus its own hash, then
    # restore the original schema. Independent FINALIZE evidence must expose it.
    rewrite(c, 'evaluation_campaign_receipts', d['campaign_id'], lambda value: value.update(
        comparison_id=comparison.data['comparison_id'], comparison_sha256=comparison.fact_sha256,
        assessment_id=assessment.data['assessment_id'], assessment_sha256=assessment.fact_sha256,
        trial_census=census, trial_census_sha256=digest(census)))
    with pytest.raises(ValueError):
        inspect_evaluation_campaign(c, d['campaign_id'])
    gate = evo.evaluate_evolution_gate(c, cand['card'].ref, assessment.data['assessment_id'], POLICY_ID)
    assert not gate['eligible'] and gate['status'] == 'INTEGRITY_BLOCKED'


def test_all_new_campaign_facts_reject_update_delete_and_replace(scenario):
    info, c = scenario, scenario['connection']
    evaluate(info, support.candidate(info))
    from axis_evo.evaluation_campaign_storage import TABLES
    for table in TABLES:
        before = [tuple(r) for r in c.execute(f'SELECT * FROM main.{table}')]
        for sql in (f'UPDATE main.{table} SET fact_json=fact_json', f'DELETE FROM main.{table}',
                    f'INSERT OR REPLACE INTO main.{table} SELECT * FROM main.{table} LIMIT 1'):
            with pytest.raises(sqlite3.IntegrityError):
                c.execute(sql)
            assert [tuple(r) for r in c.execute(f'SELECT * FROM main.{table}')] == before


def test_concurrent_promotion_consumes_one_approval_and_rollback_is_only_routing(scenario):
    info, c = scenario, scenario['connection']
    cand = support.candidate(info)
    _, receipt, _ = evaluate(info, cand)
    proposal = evo.propose_skill_promotion(c, cand['case'].data['case_id'], cand['card'].ref,
        receipt.data['assessment_id'], gate_policy_id=POLICY_ID)
    evo.approve_skill_promotion(c, proposal.data['proposal_id'], proposal.fact_sha256)
    barrier = Barrier(2)
    def run(_):
        db = connect_database(info['path'])
        try:
            barrier.wait()
            try:
                evo.promote_evaluated_skill(db, proposal.data['proposal_id'], proposal.fact_sha256)
                return 'PROMOTED'
            except ValueError:
                return 'REJECTED'
        finally:
            db.close()
    with ThreadPoolExecutor(2) as pool:
        assert sorted(pool.map(run, (0, 1))) == ['PROMOTED', 'REJECTED']
    assert c.execute('SELECT count(*) FROM skill_promotion_receipts').fetchone()[0] == 1
    assert evo.resolve_preferred_skill(c, cand['card'].skill_id) is None
    previous = None
    for ref in (cand['card'].ref, info['reference'].ref):
        activation = evo.propose_skill_activation(c, ref, expected_previous_event_id=previous)
        evo.approve_skill_activation(c, activation.data['activation_id'], activation.fact_sha256)
        event = evo.activate_approved_skill(c, activation.data['activation_id'], activation.fact_sha256)
        previous = event.data['activation_id']
    assert evo.resolve_preferred_skill(c, info['reference'].skill_id) == info['reference'].ref
    assert [r[0] for r in c.execute('SELECT skill_version FROM skill_activation_events ORDER BY activation_seq')] == [2, 1]
    assert info['manager'].get_current_state(cand['card'].skill_id, cand['card'].skill_version) == 'TRUSTED'
    with pytest.raises(ValueError):
        evo.promote_evaluated_skill(c, proposal.data['proposal_id'], proposal.fact_sha256)
