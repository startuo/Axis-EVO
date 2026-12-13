"""Prospective generation-scoped evidence, using real frozen Core and SQLite."""
import json
from pathlib import Path
import sqlite3
import sys

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from fixtures import evolution_support as support

from axis_evo import skill_evolution as evo
from axis_evo.skill_trust import create_trust_assessment
from axis_evo.evaluation_campaign import (POLICY_ID, enable_campaign_policy, create_evaluation_campaign,
    execute_evaluation_campaign, seal_evaluation_campaign, inspect_evaluation_campaign)
from axis_evo.evaluation_campaign_storage import initialize_evaluation_campaign_schema
from axis_evo.evaluation_campaign_adapter import bind_campaign_adapter


class Adapter:
    adapter_name = 'prospective-offline'
    model_id = 'deterministic-file-plan'
    campaign_transport = {'kind': 'injected-test', 'config_id': 'deterministic-file-plan-v1'}

    def __init__(self, connection, fail_case=None):
        self.c, self.calls, self.fail_case = connection, [], fail_case

    def plan(self, request_json):
        from axis_evo.planning_adapter import PlanningResponse
        assert not self.c.in_transaction
        request = json.loads(request_json)
        goal = request['task_spec']['goal']
        case_id = next(case['case_id'] for case in support.suite_definition()['cases']
                       if case['task_spec']['goal'] == goal)
        self.calls.append(request_json)
        return PlanningResponse(support.plan_text(case_id, 'fail' if case_id == self.fail_case else 'pass'),
                                self.adapter_name, self.model_id)


@pytest.fixture
def scenario(tmp_path):
    info = support.setup(tmp_path / 'campaign')
    c = info['connection']
    initialize_evaluation_campaign_schema(c)
    scope = enable_campaign_policy(c)
    info['scope'] = scope
    try:
        yield info
    finally:
        c.close()


def campaign(info, cand):
    return create_evaluation_campaign(info['connection'], cand['card'].ref,
        {'adapter_name': Adapter.adapter_name, 'model_id': Adapter.model_id,
         'profile_id': 'offline-reviewed', 'profile_revision': 1, 'config_sha256': 'a' * 64,
         'transport': Adapter.campaign_transport,
         'effective_parameters': {'model': Adapter.model_id, 'stream': False, 'n': 1}})


def promote(info, cand, result):
    c = info['connection']
    p = evo.propose_skill_promotion(c, cand['case'].data['case_id'], cand['card'].ref,
                                   result.data['assessment_id'], gate_policy_id=POLICY_ID)
    evo.approve_skill_promotion(c, p.data['proposal_id'], p.fact_sha256)
    evo.promote_evaluated_skill(c, p.data['proposal_id'], p.fact_sha256)
    return p


def test_v1_v2_v3_v4_use_complete_new_role_trials_without_mutating_v1(scenario):
    info, receipts = scenario, []
    c = info['connection']
    old_governance = dict(c.execute('SELECT * FROM evolution_governance').fetchone())
    for version in (2, 3, 4):
        cand = support.candidate(info)
        manifest = campaign(info, cand)
        adapter = Adapter(c)
        result = execute_evaluation_campaign(c, manifest.data['campaign_id'], bind_campaign_adapter(adapter, manifest.data['profile']))
        assert len(adapter.calls) == 10
        gate = evo.evaluate_evolution_gate(c, cand['card'].ref, result.data['assessment_id'], POLICY_ID)
        assert gate['eligible'], gate
        receipts.append(promote(info, cand, result))
        assert cand['card'].skill_version == version
        info['reference'] = cand['card']
        info['source_assessment'] = create_trust_assessment(c, cand['card'].ref)
    assert dict(c.execute('SELECT * FROM evolution_governance').fetchone()) == old_governance
    assert c.execute('SELECT count(*) FROM shadow_trial_intents').fetchone()[0] == 30
    assert c.execute('SELECT count(*) FROM shadow_trial_results').fetchone()[0] == 30
    from axis_evo.skill_evolution_promotion import _receipt
    for p in receipts:
        assert _receipt(c, p.data['proposal_id']).data['target_state'] == 'TRUSTED'
    c.execute('PRAGMA query_only=ON')
    report = inspect_evaluation_campaign(c, manifest.data['campaign_id'])
    assert report['policyId'] == POLICY_ID and report['sealed']
    assert len(report['trials']) == 10


def test_same_candidate_cannot_get_a_second_campaign_or_replay_model_calls(scenario):
    info, c = scenario, scenario['connection']
    cand = support.candidate(info)
    manifest = campaign(info, cand)
    with pytest.raises((ValueError, sqlite3.Error)):
        campaign(info, cand)
    adapter = Adapter(c)
    bound = bind_campaign_adapter(adapter, manifest.data['profile'])
    execute_evaluation_campaign(c, manifest.data['campaign_id'], bound)
    with pytest.raises((ValueError, sqlite3.Error)):
        execute_evaluation_campaign(c, manifest.data['campaign_id'], bound)
    assert len(adapter.calls) == 10


def test_unsealed_or_missing_declared_results_never_grant_promotion(scenario):
    info, c = scenario, scenario['connection']
    cand = support.candidate(info)
    manifest = campaign(info, cand)
    result = seal_evaluation_campaign(c, manifest.data['campaign_id'])
    report = inspect_evaluation_campaign(c, manifest.data['campaign_id'])
    assert report['sealed'] and not report['complete']
    assert not evo.evaluate_evolution_gate(c, cand['card'].ref, result.data['assessment_id'], POLICY_ID)['eligible']


def test_old_v1_policy_remains_default_and_scope_requires_explicit_init(tmp_path):
    info = support.setup(tmp_path / 'v1')
    try:
        cand = support.candidate(info)
        evaluated = support.evaluate(info, cand)
        assert evo.evaluate_evolution_gate(info['connection'], cand['card'].ref,
            evaluated['assessment'].data['assessment_id'])['eligible']
        with pytest.raises(ValueError):
            enable_campaign_policy(info['connection'])
    finally:
        info['connection'].close()


def test_model_dispatch_cannot_be_fabricated_after_trial_results(scenario):
    from axis_evo.evaluation_campaign import _parameters
    from axis_evo.evaluation_campaign_storage import _insert
    from axis_evo.shadow_evaluation import reserve_shadow_trial, record_shadow_trial_result
    from axis_evo.planning_adapter import PlanningResponse
    from axis_evo.events import utc_now
    from axis_evo.skill_card import SkillRef
    info, c = scenario, scenario['connection']
    cand = support.candidate(info)
    manifest = campaign(info, cand)
    slot = manifest.data['slots'][0]
    ref = SkillRef(**manifest.data['reference_skill_ref'])
    reserve_shadow_trial(c, manifest.data['suite_id'], slot['case_id'], ref,
        Adapter.adapter_name, Adapter.model_id, planning_parameters=_parameters(manifest), trial_id=slot['trial_id'])
    record_shadow_trial_result(c, slot['trial_id'], PlanningResponse(support.plan_text(slot['case_id']),
        Adapter.adapter_name, Adapter.model_id))
    # Direct append attacks must fail at the persistent boundary, even if all
    # canonical hashes in a fabricated claim are recomputed correctly.
    with pytest.raises(sqlite3.IntegrityError, match='precede'):
        _insert(c, 'evaluation_dispatches', {'schema_version': 1, 'claim_id': 'late-claim',
            'campaign_id': manifest.data['campaign_id'], 'phase': 'EVALUATE', 'slot_id': 'one',
            'campaign_sha256': manifest.fact_sha256, 'proof': {}, 'created_at': utc_now()})
    assert c.execute('SELECT count(*) FROM evaluation_dispatches').fetchone()[0] == 0
