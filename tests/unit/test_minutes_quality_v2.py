import pytest

from examples.minutes_quality_demo import fixture, annotated_review, span
from axis_evo.minutes_quality import evaluate_minutes
from axis_evo.minutes_quality_v2 import adjudicate_minutes, digest


def run(reviews, *, validity='PENDING', groups=None, timing='POSTHOC', reference_review=None):
    initial, reference, output, _ = fixture()
    context = {'reference_sha256': reference.sha256, 'reference_timing': timing,
        'reference_validity': validity, 'reviewer_declarations': [
            {'reviewer_id': r['reviewer_id'], 'independence_group': (groups or {}).get(r['reviewer_id'],r['reviewer_id']),
             'version_blind': False, 'prior_exposure': 'YES'} for r in reviews]}
    return adjudicate_minutes(initial,{**initial,'minutes.md':output.encode()},reference,
        expected_reference_sha256=reference.sha256,candidate_author='synthetic-author',
        context=context,expected_context_sha256=digest(context),reviews=reviews,reference_review=reference_review)['report']


def test_full_output_disagreement_is_explicit_and_original_reports_survive():
    initial, reference, output, quotes = fixture()
    clear=annotated_review(reference,output,quotes,reviewer='r1')
    issue=annotated_review(reference,output,quotes,reviewer='r2')
    issue['unsupported_claims']={'status':'ISSUES','reason':'constructed disputed claim',
        'issues':[{'severity':'MAJOR','output_span':span('minutes.md',output,'11月6日前'),'reason':'disputed interpretation'}]}
    before=evaluate_minutes(initial,{**initial,'minutes.md':output.encode()},reference,
        expected_reference_sha256=reference.sha256,candidate_author='synthetic-author',reviews=[clear,issue])
    assert before['report']['disputes']==[]
    assert before['report']['disposition']=='REPORTED_MAJOR_FAILURE'
    after=run([clear,issue])
    assert after['disposition']=='DISPUTED' and after['full_output_audit_disputed']
    assert after['legacy_report']==before


def test_disputed_reference_blocks_a_formally_positive_annotation():
    _,reference,output,quotes=fixture()
    review=annotated_review(reference,output,quotes)
    assert run([review],validity='DISPUTED')['disposition']=='REFERENCE_DISPUTED'


def test_different_ids_do_not_hide_declared_shared_independence_group():
    _,reference,output,quotes=fixture()
    reviews=[annotated_review(reference,output,quotes,reviewer=x) for x in ['r1','r2']]
    report=run(reviews,groups={'r1':'same-llm-family-context','r2':'same-llm-family-context'})
    assert 'DECLARED_CORRELATED_REVIEWERS' in report['evidence_concerns']
    assert not report['adoption_authorized']


def test_self_declared_human_and_arbitrary_receipt_never_authenticate_truth():
    _,reference,output,quotes=fixture()
    review=annotated_review(reference,output,quotes,kind='HUMAN')
    receipt={'reviewer_id':'reference-reviewer','reference_sha256':reference.sha256,'record_sha256':'0'*64}
    report=run([review],validity='CONFIRMED',reference_review=receipt)
    assert report['disposition']=='NO_FAILURE_REPORTED_WITH_DECLARED_HUMAN_REVIEWS'
    assert report['semantic_truth']=='NOT_ESTABLISHED_BY_SOFTWARE'
    assert report['human_calibration']=='PENDING'


def test_same_wrong_quote_still_demonstrates_the_semantic_capability_boundary():
    _,reference,output,quotes=fixture()
    review=annotated_review(reference,output,quotes)
    for f in review['findings']:f['output_spans']=[span('minutes.md',output,'草稿，待审核')]
    assert run([review])['disposition']=='PROVISIONAL_NO_FAILURE_REPORTED'


def test_context_changes_cannot_reuse_a_pinned_identity():
    initial,reference,output,_=fixture()
    context={'reference_sha256':reference.sha256,'reference_timing':'PRE_OUTPUT',
             'reference_validity':'PENDING','reviewer_declarations':[]}
    old_digest=digest(context);context['reference_validity']='CONFIRMED'
    with pytest.raises(ValueError):
        adjudicate_minutes(initial,{**initial,'minutes.md':output.encode()},reference,
            expected_reference_sha256=reference.sha256,candidate_author='synthetic-author',
            context=context,expected_context_sha256=old_digest)
