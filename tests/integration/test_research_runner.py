"""A/B/C share exact outcomes; no production DB or execution authority bypass."""
import json
from pathlib import Path
import sys

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from fixtures import evolution_support as evolution, research_support as data_support
from axis_evo import skill_evolution as evo
from axis_evo.research_dataset import load_research_dataset
from axis_evo.research_runner import (build_research_protocol, create_research_experiment,
    execute_research_experiment, inspect_research_experiment, export_research_results, seal_research_experiment)
from axis_evo.planning_adapter import PlanningResponse
from axis_evo.skill_evolution_storage import digest


class Adapter:
    adapter_name = data_support.PROFILE['adapter_name']
    model_id = data_support.PROFILE['model_id']
    campaign_transport = data_support.PROFILE['transport']

    def __init__(self, crash=False):
        self.calls, self.crash = [], crash

    def plan(self, request_json):
        request = json.loads(request_json)
        assert 'oracle' not in request
        assert 'FINAL_HOLDOUT' not in request_json
        self.calls.append(request)
        if self.crash:
            raise RuntimeError('simulated controller interruption, not a transport result')
        assertion = request['task_spec']['acceptance']['file_assertions'][0]
        plan = {'schema_version': 1, 'steps': [{'step_id': 'write-config', 'tool_name': 'write_file',
            'arguments': {'path': assertion['path'], 'content': assertion['expected']}}]}
        return PlanningResponse(json.dumps(plan), self.adapter_name, self.model_id)


@pytest.fixture
def prepared(tmp_path):
    info = evolution.setup(tmp_path / 'source')
    c = info['connection']
    candidate = evolution.candidate(info)
    from axis_evo.evaluation_campaign import enable_campaign_policy, create_evaluation_campaign, execute_evaluation_campaign
    from axis_evo.evaluation_campaign_storage import initialize_evaluation_campaign_schema
    from axis_evo.evaluation_campaign_adapter import bind_campaign_adapter
    initialize_evaluation_campaign_schema(c)
    enable_campaign_policy(c)
    gate_campaign = create_evaluation_campaign(c, candidate['card'].ref, data_support.PROFILE)
    class GateAdapter(Adapter):
        def plan(self, request):
            value = json.loads(request)
            # Independently constructed negative control: every candidate task
            # fails exact-byte Oracle, while reference tasks pass. Not live data.
            text = evolution.plan_text(value['task_spec']['task_id'],
                'fail' if value['skill_card']['skill_version'] > 1 else 'pass')
            return PlanningResponse(text, self.adapter_name, self.model_id)
    gate_result = execute_evaluation_campaign(c, gate_campaign.data['campaign_id'],
        bind_campaign_adapter(GateAdapter(), data_support.PROFILE))
    activation = evo.propose_skill_activation(c, info['reference'].ref)
    evo.approve_skill_activation(c, activation.data['activation_id'], activation.fact_sha256)
    evo.activate_approved_skill(c, activation.data['activation_id'], activation.fact_sha256)
    root, _ = data_support.dataset(tmp_path / 'dataset')
    dataset = load_research_dataset(root, 'dataset.json')
    protocol = build_research_protocol(c, dataset, info['reference'].ref, candidate['card'].ref,
        data_support.PROFILE, source_commit='a' * 40, case_role='DEVELOPMENT',
        gate_assessment_id=gate_result.data['assessment_id'])
    out = tmp_path / 'disposable-experiment'
    before = evolution.facts(c)
    create_research_experiment(c, out, dataset, protocol, protocol.fact_sha256)
    try:
        yield info, dataset, protocol, out, before
    finally:
        c.close()


def test_abc_shared_candidates_and_outcomes_are_real_core_trials(prepared):
    info, dataset, protocol, out, before = prepared
    adapter = Adapter()
    report = execute_research_experiment(out, dataset, adapter, protocol.fact_sha256)
    assert len(adapter.calls) == 4  # two cases * two exact versions, not six calls
    assert report['conditions']['A']['total'] == report['conditions']['C']['total'] == 2
    assert report['conditions']['A']['passed'] == report['conditions']['B']['passed'] == 2
    assert report['actualModelCalls'] == 4
    assert report['conditions']['A']['trialIds'] == report['conditions']['C']['trialIds']
    assert report['reportedTokenUsage'] is None
    assert report['tokenUsageStatus'] == 'TOKEN_USAGE_UNAVAILABLE'
    assert evolution.facts(info['connection']) == before
    assert info['connection'].execute('SELECT count(*) FROM runs').fetchone()[0] == 0
    execute_research_experiment(out, dataset, adapter, protocol.fact_sha256)
    assert len(adapter.calls) == 4


def test_missing_approval_and_mismatch_never_create_an_experiment(tmp_path):
    info = evolution.setup(tmp_path / 'source')
    try:
        root, _ = data_support.dataset(tmp_path / 'dataset')
        dataset = load_research_dataset(root, 'dataset.json')
        with pytest.raises(ValueError):
            create_research_experiment(info['connection'], tmp_path / 'bad', dataset, None, None)
        assert not (tmp_path / 'bad').exists()
    finally:
        info['connection'].close()


def test_submitted_unknown_is_not_retried_but_unsubmitted_slots_continue(prepared):
    _, dataset, protocol, out, _ = prepared
    crashed = Adapter(crash=True)
    with pytest.raises(RuntimeError):
        execute_research_experiment(out, dataset, crashed, protocol.fact_sha256)
    assert len(crashed.calls) == 1
    pending = inspect_research_experiment(out)
    assert pending['unknownAttempts'] == 1
    resumed = Adapter()
    report = execute_research_experiment(out, dataset, resumed, protocol.fact_sha256)
    assert len(resumed.calls) == 3
    assert report['unknownAttempts'] == 1 and report['actualModelCalls'] is None
    assert report['modelDispatchReservations'] == 4
    assert report['conditions']['A']['total'] == 2


def test_exports_are_whitelisted_and_keep_exact_denominators(prepared, tmp_path):
    _, dataset, protocol, out, _ = prepared
    execute_research_experiment(out, dataset, Adapter(), protocol.fact_sha256)
    paths = export_research_results(out, tmp_path / 'public-export')
    assert set(paths) == {'json', 'csv', 'markdown'}
    raw = '\n'.join(Path(path).read_text('utf-8') for path in paths.values())
    for forbidden in ('oracle_path', 'expected_files', 'initial_files', 'request_json', 'response_text', str(dataset.root)):
        assert forbidden not in raw
    report = json.loads(Path(paths['json']).read_text('utf-8'))
    assert report['conditions']['C']['total'] == 2
    assert report['verifiedCost'] is None


def test_formal_holdout_is_not_consumed_by_this_milestone(prepared):
    info, dataset, _, _, _ = prepared
    with pytest.raises(ValueError, match='holdout|formal'):
        build_research_protocol(info['connection'], dataset, info['reference'].ref,
            info['manager'].get_version(info['reference'].skill_id, 2).ref, data_support.PROFILE,
            source_commit='a' * 40, case_role='FINAL_HOLDOUT')


@pytest.mark.parametrize('mutation', ['empty_slots', 'missing_case', 'duplicate_slot', 'holdout_as_development', 'extra_attempt'])
def test_even_reapproved_malformed_universes_fail_before_disposable_creation(prepared, tmp_path, mutation):
    from axis_evo.skill_evolution_storage import EvolutionFact
    from axis_evo.hashing import canonical_json_bytes
    info, dataset, protocol, _, _ = prepared
    value = protocol.data
    if mutation == 'empty_slots':
        value['slots'] = []
    elif mutation == 'missing_case':
        value['case_ids'].pop()
    elif mutation == 'duplicate_slot':
        value['slots'][1] = value['slots'][0]
    elif mutation == 'extra_attempt':
        value['slots'][0]['attempt'] = 2
    else:
        holdout = next(c for c in dataset.data['cases'] if c['case_role'] == 'FINAL_HOLDOUT')
        from axis_evo.research_dataset import load_research_case
        definition = load_research_case(dataset, holdout['case_id'])['definition']
        value['case_ids'] = [holdout['case_id']]
        value['suite_definition']['cases'] = [definition]
        value['suite_definition_sha256'] = digest([definition])
        refs = [value['selection']['conditions'][name] for name in ('A', 'B')]
        value['slots'] = [{**value['slots'][i], 'case_id': holdout['case_id'],
            'slot_id': 'slot_' + digest([holdout['case_id'], ref])[:32]} for i, ref in enumerate(refs)]
    changed = EvolutionFact(canonical_json_bytes(value).decode(), digest(value))
    with pytest.raises(ValueError):
        create_research_experiment(info['connection'], tmp_path / 'forged', dataset, changed, changed.fact_sha256)
    assert not (tmp_path / 'forged').exists()


def test_extra_core_sampling_and_wrong_intent_fail_before_any_model_dispatch(prepared):
    from axis_evo import research_storage as journal
    from axis_evo.shadow_evaluation import reserve_shadow_trial
    from axis_evo.skill_card import SkillRef
    _, dataset, protocol, out, _ = prepared
    d = protocol.data
    c = journal.connect(out)
    reserve_shadow_trial(c, d['suite_definition']['suite_id'], d['case_ids'][0],
        SkillRef(**d['selection']['conditions']['A']), Adapter.adapter_name, Adapter.model_id)
    c.close()
    adapter = Adapter()
    with pytest.raises(ValueError, match='Undeclared Core Trials'):
        execute_research_experiment(out, dataset, adapter, protocol.fact_sha256)
    assert not adapter.calls


def test_explicit_seal_keeps_unknown_and_blocks_unsubmitted_model_dispatch(prepared):
    _, dataset, protocol, out, _ = prepared
    with pytest.raises(RuntimeError):
        execute_research_experiment(out, dataset, Adapter(crash=True), protocol.fact_sha256)
    seal_research_experiment(out, protocol.fact_sha256)
    adapter = Adapter()
    report = execute_research_experiment(out, dataset, adapter, protocol.fact_sha256)
    assert not adapter.calls and report['sealed'] and report['unknownAttempts'] == 1
    assert report['conditions']['A']['total'] == 2
