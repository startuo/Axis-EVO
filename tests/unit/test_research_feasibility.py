import hashlib
import pytest
from axis_evo.research_feasibility import prepare_feasibility


def sha(s):return hashlib.sha256(s.encode()).hexdigest()


def cases():
    return [{'case_id':role+str(i),'semantic_cluster':'event-'+role+str(i),
        'source_sha256':sha(role+str(i)),'origin_sha256':sha('origin-'+role+str(i)),
        'policy_sha256':sha('fixed policy'),'reference_sha256':sha('ref-'+role+str(i)),
        'role':role,'development_block':i//2+1 if role=='DEVELOPMENT' else None}
        for role,n in [('DEVELOPMENT',6),('GATE',4),('EVALUATION',8)] for i in range(n)]


def prepare(value):return prepare_feasibility(value,exposed_source_hashes=[sha('old')],exposed_origin_hashes=[sha('old-origin')])


def test_smaller_schedule_uses_shared_baseline_and_keeps_budget_and_dependencies():
    first=prepare(cases());assert first==prepare(list(reversed(cases())))
    m=first['manifest'];assert len(m['slots'])==96
    positions={s['slot_id']:i for i,s in enumerate(m['slots'])}
    assert sum(s['phase']=='GATE' and s['arm']=='S0' for s in m['slots'])==4
    assert sum(s['phase']=='EVALUATION' and s['arm']=='S0' for s in m['slots'])==8
    for s in m['slots']:
        for parent in s['depends_on']:assert positions[parent]<positions[s['slot_id']]
    assert m['human_hours'] is None and m['money_budget'] is None
    assert m['status']=='PROPOSAL_NOT_AUTHORIZED' and m['external_calls_made']==0


@pytest.mark.parametrize('field,value',[('role','FINAL_HOLDOUT'),('source_sha256',sha('old')),
    ('origin_sha256',sha('old-origin')),('development_block',1),('policy_sha256',sha('changed'))])
def test_exposed_data_role_leak_and_policy_changes_are_rejected(field,value):
    c=cases();c[-1][field]=value
    with pytest.raises(ValueError):prepare(c)


def test_same_story_under_new_filename_is_not_independent():
    c=cases();c[-1]['origin_sha256']=c[0]['origin_sha256']
    with pytest.raises(ValueError):prepare(c)
