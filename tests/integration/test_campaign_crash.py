"""M18/M19: process hard exit is distinct from ordinary exception rollback."""
import json
import os
from pathlib import Path
import sqlite3
import subprocess
import sys

import pytest

from test_evaluation_campaign import scenario, campaign, Adapter
from fixtures import evolution_support as support
from axis_evo import skill_evolution as evo
from axis_evo.evaluation_campaign import POLICY_ID, execute_evaluation_campaign
from axis_evo.evaluation_campaign_adapter import bind_campaign_adapter
from axis_evo.process_limits import child_environment


@pytest.mark.parametrize('fault,expected_state,receipt_count', [('E11', 'SHADOW', 0), ('E12', 'TRUSTED', 1)])
def test_campaign_promotion_hard_exit_preserves_atomic_receipt_and_state(scenario, tmp_path, fault, expected_state, receipt_count):
    info, c = scenario, scenario['connection']
    cand = support.candidate(info)
    manifest = campaign(info, cand)
    result = execute_evaluation_campaign(c, manifest.data['campaign_id'],
        bind_campaign_adapter(Adapter(c), manifest.data['profile']))
    proposal = evo.propose_skill_promotion(c, cand['case'].data['case_id'], cand['card'].ref,
        result.data['assessment_id'], gate_policy_id=POLICY_ID)
    evo.approve_skill_promotion(c, proposal.data['proposal_id'], proposal.fact_sha256)
    before = {table: [tuple(r) for r in c.execute(f'SELECT * FROM {table}')] for table in
              ('evaluation_policy_scopes', 'evaluation_campaigns', 'evaluation_dispatches',
               'evaluation_campaign_receipts', 'shadow_trial_intents', 'shadow_trial_results', 'evolution_governance')}
    fault_root = tmp_path / fault
    fault_root.mkdir()
    (fault_root / 'input.json').write_text(json.dumps({'database': str(info['path']),
        'proposal_id': proposal.data['proposal_id'], 'proposal_sha256': proposal.fact_sha256}), encoding='utf-8')
    repo = Path(__file__).resolve().parents[2]
    env = child_environment()
    env['PYTHONPATH'] = str(repo / 'src')
    env['PYTHONIOENCODING'] = 'utf-8'
    completed = subprocess.run([sys.executable, str(repo / 'tests/fixtures/campaign_crash_worker.py'),
        str(fault_root), fault], cwd=repo, env=env, capture_output=True, text=True, encoding='utf-8', timeout=60)
    assert completed.returncode == 70, completed.stderr
    raw = sqlite3.connect(info['path'])
    try:
        state = raw.execute('SELECT state FROM skill_state_events WHERE skill_id=? AND skill_version=? '
            'ORDER BY transition_seq DESC LIMIT 1', (cand['card'].skill_id, cand['card'].skill_version)).fetchone()[0]
        assert state == expected_state
        assert raw.execute('SELECT count(*) FROM skill_promotion_receipts').fetchone()[0] == receipt_count
        assert raw.execute('SELECT count(*) FROM skill_promotion_approvals').fetchone()[0] == 1
        assert raw.execute('SELECT count(*) FROM skill_activation_events').fetchone()[0] == 0
        for table, rows in before.items():
            assert raw.execute(f'SELECT * FROM {table}').fetchall() == rows
    finally:
        raw.close()
    boundary = json.loads((fault_root / 'boundary.json').read_text('utf-8'))
    assert boundary['in_transaction'] is (fault == 'E11')
    (fault_root / 'result.json').write_text(json.dumps({'fault': fault, 'exitCode': completed.returncode,
        'boundary': boundary, 'observedState': state, 'promotionReceipts': receipt_count,
        'immutableCampaignAndTrialRowsPreserved': True, 'automaticReplay': False}), encoding='utf-8')


def test_campaign_hard_exit_after_dispatch_keeps_all_declared_unknowns_and_never_replays(scenario, tmp_path):
    from axis_evo.evaluation_campaign import inspect_evaluation_campaign
    info, c = scenario, scenario['connection']
    cand = support.candidate(info)
    manifest = campaign(info, cand)
    fault_root = tmp_path / 'model-entry'
    fault_root.mkdir()
    (fault_root / 'input.json').write_text(json.dumps({'action': 'evaluate', 'database': str(info['path']),
        'campaign_id': manifest.data['campaign_id'], 'profile': manifest.data['profile']}), encoding='utf-8')
    repo = Path(__file__).resolve().parents[2]
    env = child_environment()
    env['PYTHONPATH'] = str(repo / 'src')
    env['PYTHONIOENCODING'] = 'utf-8'
    process = subprocess.run([sys.executable, str(repo / 'tests/fixtures/campaign_crash_worker.py'),
        str(fault_root), 'MODEL'], cwd=repo, env=env, capture_output=True, text=True, encoding='utf-8', timeout=60)
    assert process.returncode == 70, process.stderr
    raw = sqlite3.connect(info['path'])
    assert raw.execute('SELECT count(*) FROM shadow_trial_intents').fetchone()[0] == 10
    assert raw.execute('SELECT count(*) FROM shadow_trial_results').fetchone()[0] == 0
    assert raw.execute("SELECT count(*) FROM evaluation_dispatches WHERE phase='TRIAL'").fetchone()[0] == 1
    assert raw.execute('SELECT count(*) FROM evaluation_campaign_receipts').fetchone()[0] == 0
    assert raw.execute('SELECT count(*) FROM runs').fetchone()[0] == 0
    raw.close()
    report = inspect_evaluation_campaign(c, manifest.data['campaign_id'])
    assert report['unknownCount'] == 10 and report['dispatchClaimCount'] == 1 and not report['sealed']
    adapter = Adapter(c)
    with pytest.raises(ValueError):
        execute_evaluation_campaign(c, manifest.data['campaign_id'], bind_campaign_adapter(adapter, manifest.data['profile']))
    assert not adapter.calls
    assert info['manager'].get_current_state(cand['card'].skill_id, cand['card'].skill_version) == 'SHADOW'
