"""Meaningful identity, omission, dispute and anti-laundering checks."""
import copy
import hashlib

import pytest

from axis_evo.hashing import canonical_json_bytes
from axis_evo.minutes_quality import evaluate_minutes, prepare_reference, inspect_artifact
from examples.minutes_quality_demo import fixture, annotated_review, challenges, span


def evaluate(initial, reference, output, reviews=(), **kwargs):
    return evaluate_minutes(initial, {**initial, 'minutes.md': output.encode()}, reference,
        expected_reference_sha256=reference.sha256, candidate_author='synthetic-author', reviews=reviews, **kwargs)['report']


def test_artifact_and_nine_semantic_mutations_remain_failures():
    rows = {r['challenge']: r['report'] for r in challenges()}
    assert rows.pop('faithful')['disposition'] == 'PROVISIONAL_NO_FAILURE_REPORTED'
    assert rows.pop('empty')['disposition'] == 'INVALID_ARTIFACT'
    assert len(rows) == 10
    assert all(r['disposition'] == 'REPORTED_MAJOR_FAILURE' for r in rows.values())
    assert all(not r['adoption_authorized'] and r['quality_improved'] == 'NOT_INFERRED' for r in rows.values())


def test_no_review_is_unknown_not_success_and_denominators_stay_fixed():
    initial, reference, output, _ = fixture()
    report = evaluate(initial, reference, output)
    assert report['disposition'] == 'INSUFFICIENT_EVIDENCE'
    assert sum(d['UNKNOWN'] for d in report['dimensions'].values()) == 10
    assert sum(d['denominator'] for d in report['dimensions'].values()) == 10


@pytest.mark.parametrize('raw', [b'', b' \n\t', b'\xff', b'\0hello'])
def test_invalid_artifacts_are_detected_without_semantic_reviewer(raw):
    initial, _, _, _ = fixture()
    assert inspect_artifact(initial, {**initial, 'minutes.md': raw})['status'] == 'FAIL'


def test_changed_inputs_extra_output_or_missing_output_are_independent_failures():
    initial, _, output, _ = fixture()
    for files in ({**initial, 'minutes.md': output.encode(), 'extra.txt': b'x'},
                  {**initial, 'meeting.md': b'tampered', 'minutes.md': output.encode()}, initial):
        assert inspect_artifact(initial, files)['status'] == 'FAIL'


def test_reference_identity_and_source_are_pinned_not_defined_by_candidate():
    initial, reference, output, _ = fixture()
    with pytest.raises(ValueError):
        evaluate_minutes(initial, {**initial, 'minutes.md': output.encode()}, reference,
            expected_reference_sha256='0'*64, candidate_author='synthetic-author')
    with pytest.raises(ValueError):
        evaluate({**initial, 'meeting.md': b'changed source'}, reference, output)
    criteria = reference.data['criteria']
    criteria[0]['obligation'] = 'Changed after viewing output'
    altered = prepare_reference('synthetic-closed-evaluation-challenge', initial, criteria)
    assert altered.sha256 != reference.sha256


@pytest.mark.parametrize('change', ['output', 'quote', 'omission', 'duplicate', 'self_review', 'new_criterion'])
def test_stale_or_fabricated_evidence_is_rejected(change):
    initial, reference, output, quotes = fixture()
    review = annotated_review(reference, output, quotes)
    if change == 'output':
        output += 'new content'
    elif change == 'quote':
        review['findings'][0]['output_spans'][0]['quote'] = 'not in output'
    elif change == 'omission':
        review['findings'].pop()
    elif change == 'duplicate':
        review['findings'][0] = copy.deepcopy(review['findings'][1])
    elif change == 'self_review':
        review['reviewer_id'] = 'synthetic-author'
    else:
        review['findings'][0]['criterion_id'] = 'candidate_defined_standard'
    with pytest.raises(ValueError):
        evaluate(initial, reference, output, [review])


def test_conflict_cannot_be_healed_by_a_later_positive_review():
    initial, reference, output, quotes = fixture()
    first = annotated_review(reference, output, quotes, reviewer='r1', errors={'due': ('FAIL', '11月6日前', '存在日期解释争议')})
    second = annotated_review(reference, output, quotes, reviewer='r2')
    report = evaluate(initial, reference, output, [first, second])
    assert report['disposition'] == 'DISPUTED'
    assert report['critical_failure_ids'] == ['due']
    assert report['disputes'] == ['due']
    assert report['dimensions']['DEADLINE'] == {'PASS': 1, 'FAIL': 0, 'UNKNOWN': 1, 'denominator': 2}


def test_llm_positive_or_mock_human_without_reference_attestation_stays_provisional():
    initial, reference, output, quotes = fixture()
    for kind in ('LLM', 'HUMAN', 'SYNTHETIC_TEST'):
        review = annotated_review(reference, output, quotes, kind=kind)
        report = evaluate(initial, reference, output, [review])
        assert report['disposition'] == 'PROVISIONAL_NO_FAILURE_REPORTED'
        assert report['reference_status'] == 'PENDING'


def test_full_output_audit_unknown_and_duplicate_context_block_positive_decisions():
    initial, reference, output, quotes = fixture()
    first = annotated_review(reference, output, quotes)
    first['unsupported_claims']['status'] = 'UNKNOWN'
    assert evaluate(initial, reference, output, [first])['disposition'] == 'INSUFFICIENT_EVIDENCE'
    second = annotated_review(reference, output, quotes, reviewer='r2')
    second['context_id'] = first['context_id']
    with pytest.raises(ValueError):
        evaluate(initial, reference, output, [first, second])


def test_unresolved_unsupported_claim_is_not_reported_as_a_confirmed_failure():
    initial, reference, output, quotes = fixture()
    review = annotated_review(reference, output, quotes)
    review['unsupported_claims'] = {'status': 'ISSUES', 'reason': '这项解释需要独立裁决',
        'issues': [{'severity': 'UNKNOWN', 'output_span': span('minutes.md', output, '11月6日前'), 'reason': '待裁决'}]}
    assert evaluate(initial, reference, output, [review])['disposition'] == 'INSUFFICIENT_EVIDENCE'


def test_quote_location_alone_cannot_prove_semantic_truth():
    initial, reference, output, quotes = fixture()
    # Intentionally dishonest all-PASS annotation. The library cannot infer its
    # semantic dishonesty; even this cannot become authenticated human truth.
    review = annotated_review(reference, output, quotes, kind='LLM')
    for finding in review['findings']:
        finding['output_spans'] = [span('minutes.md', output, '草稿，待审核')]
    assert evaluate(initial, reference, output, [review])['disposition'] == 'PROVISIONAL_NO_FAILURE_REPORTED'


def test_report_hash_covers_full_evidence_and_subjective_scores_do_not_change_failures():
    initial, reference, output, quotes = fixture()
    review = annotated_review(reference, output, quotes, errors={'due': ('MISSING', '', '未找到可核验日期')})
    result = evaluate_minutes(initial, {**initial, 'minutes.md': output.encode()}, reference,
        expected_reference_sha256=reference.sha256, candidate_author='synthetic-author', reviews=[review])
    assert result['report_sha256'] == hashlib.sha256(canonical_json_bytes(result['report'])).hexdigest()
    assert result['report']['disposition'] == 'REPORTED_MAJOR_FAILURE'
    review['subjective']['readability'] = 0
    assert result['report']['reviews'][0]['subjective']['readability'] == 3
