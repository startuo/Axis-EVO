from copy import deepcopy
import pytest
from examples.office_skill_pilot import pilot_template, validate_pilot


def test_pilot_is_pending_and_not_a_formal_experiment():
    p = pilot_template()
    assert validate_pilot(p)['source_skill_status'] == 'PENDING_REAL_SKILL'
    assert len(p['cases']) == 14
    assert p['final_holdout'] == 'NOT_FROZEN_NOT_RUN'
    assert p['formal_thesis_experiment'] == 'NOT_STARTED'


@pytest.mark.parametrize('fault', ['family', 'gate_feedback', 'reuse_feedback', 'holdout', 'execute', 'duplicate'])
def test_pilot_rejects_role_contamination_or_claimed_execution(fault):
    p = deepcopy(pilot_template())
    if fault == 'family': p['cases'][6]['task_family'] = p['cases'][0]['task_family']
    if fault == 'gate_feedback': p['revision_exposed_case_ids'] = [p['cases'][6]['case_id']]
    if fault == 'reuse_feedback': p['revision_exposed_case_ids'] = [p['cases'][-1]['case_id']]
    if fault == 'holdout': p['cases'][6]['group'] = 'FINAL_HOLDOUT'
    if fault == 'execute': p['live_pilot_executed'] = True
    if fault == 'duplicate': p['cases'][-1]['case_id'] = p['cases'][0]['case_id']
    with pytest.raises(ValueError): validate_pilot(p)


def test_private_datasets_use_unchanged_core_validator_and_reject_cross_group_reuse(tmp_path):
    import base64
    import json
    from pathlib import Path
    import sys
    sys.path.insert(0,str(Path(__file__).resolve().parents[1]))
    from fixtures.research_support import PROFILE,write_json
    from axis_evo.agent_episode_storage import seed_manifest
    from axis_evo.skill_trust_storage import digest
    from examples.office_skill_pilot import validate_private_datasets
    p=pilot_template()
    inputs={}
    manifests={}
    for group in ('DEVELOPMENT','GATE','PILOT_REUSE'):
        root=tmp_path/group
        root.mkdir()
        cases=[]
        for row in [r for r in p['cases'] if r['group']==group]:
            cid=row['case_id']
            case_root=root/cid
            seed=case_root/'seed'
            seed.mkdir(parents=True)
            raw=('ENGINEERING_FIXTURE '+cid).encode()
            (seed/'source.txt').write_bytes(raw)
            task={'schema_version':1,'task_id':cid,'title':cid,'goal':'Engineering file mechanism only.',
                'workspace':{'seed_dir':'seed'},'acceptance':{'pytest':{'enabled':False,'args':[]},
                'file_assertions':[{'path':'minutes.json','operator':'exists','expected':''}]}}
            oracle={'expected_files':{'source.txt':base64.b64encode(raw).decode(),
                'minutes.json':base64.b64encode(b'{}').decode()},'forbid_extra_files':True,'preserve_unmentioned':True}
            write_json(case_root/'task.json',task)
            write_json(case_root/'oracle.json',oracle)
            cases.append({'case_id':cid,'task_family':row['task_family'],'case_role':row['core_case_role'],
                'task_spec_path':cid+'/task.json','task_spec_sha256':digest(task),
                'seed_path':cid+'/seed','seed_manifest_sha256':seed_manifest(seed)[1],
                'oracle_path':cid+'/oracle.json','oracle_sha256':digest(oracle),
                'tool_policy_id':'portable-file-simulation-v1','allowed_tools':['read_file','write_file'],
                'model_profile_identity':PROFILE,'execution_budget':{'model_calls':1,'max_response_bytes':65536,'max_plan_steps':10}})
        manifest={'schema_version':1,'dataset_id':'engineering-'+group.lower(),'dataset_version':1,
            'data_status':'ENGINEERING_FIXTURE','created_at':'2026-10-28T00:00:00Z','cases':cases}
        write_json(root/'dataset.json',{'manifest':manifest,'dataset_manifest_sha256':digest(manifest)})
        manifests[group]=manifest
        inputs[group]=(root,'dataset.json')
    reports=validate_private_datasets(inputs,p)
    assert [r['case_count'] for r in reports]==[6,5,3]
    assert all(r['execution_started'] is False for r in reports)
    # Each separate Core manifest remains valid, but repeated content across
    # pilot groups must be rejected by the preparation admission bridge.
    dev=manifests['DEVELOPMENT']['cases'][0]
    gate=manifests['GATE']['cases'][0]
    devroot, gateroot=inputs['DEVELOPMENT'][0],inputs['GATE'][0]
    (gateroot/gate['seed_path']/'source.txt').write_bytes((devroot/dev['seed_path']/'source.txt').read_bytes())
    (gateroot/gate['oracle_path']).write_bytes((devroot/dev['oracle_path']).read_bytes())
    gate['seed_manifest_sha256']=dev['seed_manifest_sha256']
    gate['oracle_sha256']=dev['oracle_sha256']
    manifest=manifests['GATE']
    write_json(gateroot/'dataset.json',{'manifest':manifest,'dataset_manifest_sha256':digest(manifest)})
    with pytest.raises(ValueError,match='crosses pilot groups'): validate_private_datasets(inputs,p)
