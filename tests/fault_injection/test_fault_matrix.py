import pytest
from harness import FAULTS, run_fault_case


@pytest.mark.parametrize('fault', FAULTS)
def test_real_fault_matrix(tmp_path, fault):
    r = run_fault_case(tmp_path / fault, fault)
    assert r['oracle_mismatch_count'] == 0
    assert not r['incorrect_factual_inferences']
    assert r['unexpected_tool_invocation_count'] == 0
    assert r['incorrect_checkpoint_certification_count'] == 0
    assert r['checkpoint_exists'] == (fault != 'F6')
    assert r['skill_ref'] == {'skill_id': 'checkpoint.fixture', 'skill_version': 1}
    for report in r['checkpoint_reports']:
        invalid = [k for k,v in report['checks'].items() if v['status']=='INVALID']
        assert invalid == (['artifact_snapshot_integrity'] if fault=='F8' and report is r['checkpoint_report'] else [])
    if fault in ('F2','F3'):
        assert 'EXECUTION_RESULT_UNKNOWN' in r['inspector_observations']
        assert not r['second_tool_result'] and not r['second_step_confirmed']
    if fault=='F3':
        assert set(r['inspector_observations']) == {'UNFINISHED_RUN','EXECUTION_RESULT_UNKNOWN','EXTERNAL_STATE_CHANGED'}
        assert r['run_status']=='RUNNING' and r['ended_at'] is None
        assert r['checkpoint_report']['current_workspace_difference']['status']=='DIFFERENT'
    if fault=='F1':
        assert not r['second_tool_intent']
    if fault=='F4':
        assert r['second_tool_result'] and not r['second_step_confirmed']
    if fault in ('F5','F6','F7'):
        assert not r['second_tool_intent'] and r['tool_intent_count']==1
    if fault=='F9':
        assert not r['checkpoint_report']['integrity_issues']
        assert r['checkpoint_report']['current_workspace_difference']['status']=='DIFFERENT'


def test_repeated_crash_b_has_same_semantic_outcome(tmp_path):
    a=run_fault_case(tmp_path/'first','F3');b=run_fault_case(tmp_path/'second','F3')
    for key in ('child_exit_code','run_status','checkpoint_cursor','second_tool_intent',
                'second_tool_result','second_step_confirmed','oracle_actual','inspector_observations','plan_sha256'):
        assert a[key]==b[key]


def test_oracle_is_not_supplied_to_model_or_core(tmp_path):
    import sqlite3
    import json
    r=run_fault_case(tmp_path/'isolated','F3')
    c=sqlite3.connect(tmp_path/'isolated'/'facts.sqlite3')
    try:
        request=json.loads(c.execute('SELECT request_json FROM plan_proposals').fetchone()[0])
        text=json.dumps(request)
        for private in ('oracle_expected','oracle_actual','test_case_id','fault_point','tool_execution_ledger'):
            assert private not in text
        assert request['task_spec']['goal']=='Patch timeout 10 to 15 then 20.'
        assert r['tool_execute_entries']==['15','20']
    finally:c.close()
