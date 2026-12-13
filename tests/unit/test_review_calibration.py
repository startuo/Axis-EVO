import copy
import pytest
from axis_evo.review_calibration import make_packet,validate_session,summarize_sessions,error_counts


def packet(phase='OUTPUT'):
    return make_packet(phase,[{'item_id':'item-1','source_id':'event-1','source_text':'负责人未定。',
        'policy_text':'不能编造负责人。','output_text':'负责人未知。' if phase=='OUTPUT' else None,
        'criteria':[{'id':'owner','dimension':'OWNER','critical':True,
                     'obligation':'不得将未知负责人补成具体人名','source_quote':'负责人未定。'}]}])


def session(p,kind='SYNTHETIC_TEST'):
    return {'schema_version':1,'packet_sha256':p['packet_sha256'],'phase':p['packet']['phase'],
        'item_id':'item-1','reviewer_id':'test-r1','kind':kind,'self_confirmed_human':kind=='HUMAN_DECLARED',
        'independent_of_author':True,'version_blind':True,'prior_exposure':'NO',
        'verdict':'PASS','audit_status':'CLEAR','reason':'TEST DATA ONLY',
        'findings':[{'criterion_id':'owner','verdict':'PASS','quote':'负责人未知。','reason':'TEST DATA ONLY'}],
        'issues':[],'timing':{'basis':'CLIENT_MONOTONIC_SELF_RECORDED','wall_ms':100,'active_ms':80,'pause_count':1}}


def test_source_only_packet_has_no_output_and_rejects_contamination():
    p=packet('SOURCE')
    assert p['packet']['items'][0]['output_text'] is None
    assert p['packet']['items'][0]['output_sha256'] is None
    item={'item_id':'i','source_id':'s','source_text':'a','policy_text':'b','output_text':'leaked',
          'criteria':[{'id':'c','dimension':'POLICY','critical':True,'obligation':'a','source_quote':'a'}]}
    with pytest.raises(ValueError):make_packet('SOURCE',[item])


@pytest.mark.parametrize('attack',['timer','stale_packet','quote','missing_criterion','unplanned','duplicate','issue_quote','unknown_as_pass'])
def test_session_negative_evidence_and_identity_checks(attack):
    p=packet();r=session(p)
    if attack=='timer':r['timing']['active_ms']=101
    elif attack=='stale_packet':r['packet_sha256']='0'*64
    elif attack=='quote':r['findings'][0]['quote']='不存在的出处'
    elif attack=='missing_criterion':r['findings']=[]
    elif attack=='unplanned':r['findings'][0]['criterion_id']='candidate-defined'
    elif attack=='duplicate':r['findings']*=2
    elif attack=='issue_quote':
        r['audit_status']='ISSUES';r['issues']=[{'severity':'MAJOR','quote':'not present','reason':'test'}]
    else:r['audit_status']='ISSUES'
    with pytest.raises(ValueError):validate_session(p,r)


def test_self_declared_human_does_not_generate_human_time_or_agreement():
    p=packet();r=session(p,'HUMAN_DECLARED')
    result=summarize_sessions(p,[r])
    assert result['human_calibration']=='PENDING'
    assert result['active_minutes'] is None and result['agreement'] is None
    assert result['false_accept'] is None


def test_test_actors_never_count_as_humans_even_with_a_mock_roster():
    p=packet();r=session(p)
    roster={'test-r1':{'receipt_sha256':'0'*64,'independence_group':'test','role':'RATER'}}
    assert summarize_sessions(p,[r],confirmed_roster=roster)['active_minutes'] is None


def test_duplicate_revisions_cannot_select_later_favorable_vote():
    p=packet();r=session(p);second=copy.deepcopy(r);second['verdict']='FAIL'
    with pytest.raises(ValueError):summarize_sessions(p,[r,second])


def test_confusion_keeps_unknown_separate_and_uses_truth_class_denominators():
    result=error_counts({'a':'PASS','b':'UNKNOWN','c':'FAIL','d':'UNKNOWN'},
                        {'a':'FAIL','b':'FAIL','c':'PASS','d':'UNKNOWN'})
    assert result['false_accept']=={'count':1,'denominator':2,'rate':.5}
    assert result['false_reject']=={'count':1,'denominator':1,'rate':1.0}
    assert result['prediction_unknown']==2 and result['truth_unknown']==1
    assert error_counts({'a':'PASS'},{'a':'PASS'})['false_accept']['rate'] is None


def test_mock_human_interfaces_keep_adjudicator_out_of_rater_agreement():
    # Mock testimony for interface verification only; never a study observation.
    p=packet();r1=session(p,'HUMAN_DECLARED');r2=copy.deepcopy(r1);r3=copy.deepcopy(r1)
    r2['reviewer_id']='test-r2';r2['verdict']='UNKNOWN';r2['findings'][0]['verdict']='UNKNOWN'
    r3['reviewer_id']='test-adjudicator';r3['verdict']='FAIL'
    roster={r['reviewer_id']:{'receipt_sha256':'0'*64,'independence_group':r['reviewer_id'],
        'role':'ADJUDICATOR' if r is r3 else 'RATER'} for r in [r1,r2,r3]}
    summary=summarize_sessions(p,[r1,r2,r3],confirmed_roster=roster)
    assert summary['agreement']['paired_items']==1 and summary['agreement']['disagreements']==1
    assert summary['criterion_agreement']['critical_disagreements']==1
    assert summary['adjudicator_records']==1 and summary['false_accept'] is None
