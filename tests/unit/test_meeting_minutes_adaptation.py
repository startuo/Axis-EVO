"""Pinned licensed source and partial adaptation; fixtures are not live results."""
from copy import deepcopy
import hashlib
import pytest

from examples.meeting_minutes_adaptation import (
    prepare_adaptation, build_adaptation, task_goal, execution_oracle, compatibility_matrix, inspect_output_shape,
)
from axis_evo.skill_card import skill_card_from_dict
from axis_evo.shadow_evaluation import evaluate_oracle, _encoded


def test_upstream_and_executable_identities_are_separate_and_body_is_preserved():
    prepared=prepare_adaptation()
    original=prepared['originalBytes']
    record=prepared['provenance']
    card=skill_card_from_dict(prepared['skillCard'])
    assert hashlib.sha256(original).hexdigest()==record['upstream']['sha256']
    assert original.split(b'\n---\n',1)[1].decode()==card.instructions
    assert record['upstream']['sha256']!=record['executable']['cardSha256']
    assert hashlib.sha256(card.canonical_bytes()).hexdigest()==record['executable']['cardSha256']
    assert list(card.allowed_tools)==['write_file']
    assert record['compatibility']=='PARTIAL_TEXT_ONLY'
    assert record['trustAssessment']=='NOT_PERFORMED'
    assert record['feedbackEvolvedS1Generated'] is False


@pytest.mark.parametrize('fault',['source','license','commit','blob','path','url','copyright','unknown'])
def test_pinned_source_or_license_tampering_fails_closed(fault):
    p=prepare_adaptation()
    source,license,meta=p['originalBytes'],p['licenseBytes'],deepcopy(p['sourceMetadata'])
    if fault=='source':source+=b'\nrewritten'
    if fault=='license':license=license.replace(b'Copyright GitHub, Inc.',b'Copyright other')
    if fault=='commit':meta['commit']='0'*40
    if fault=='blob':meta['gitBlob']='0'*40
    if fault=='path':meta['path']='skills/another/SKILL.md'
    if fault=='url':meta['sourceUrl']='https://other.example/SKILL.md'
    if fault=='copyright':meta['copyright']='Copyright other'
    if fault=='unknown':meta['privateTranscript']='not part of source identity'
    with pytest.raises(ValueError):build_adaptation(source,license,meta)


def test_fixed_wrapper_is_outside_revisable_skill_and_keeps_markdown():
    p=prepare_adaptation()
    goal=task_goal('# Notes\nA decision was made.', '# Organization policy\nDo not invent owners.')
    assert 'minutes.md' in goal and 'write_file' in goal
    assert 'Markdown' in goal and '原文输入' in goal
    assert p['provenance']['wrapper']['sha256']
    assert 'AXIS_MEETING_FILE_WRAPPER_V1' not in p['skillCard']['instructions']
    with pytest.raises(ValueError):task_goal('x'*8193,'policy')


def test_execution_gate_does_not_certify_open_text_content_quality():
    initial={'meeting.md':b'Public transcript','organization-policy.md':b'Public policy'}
    oracle=execution_oracle(initial)
    final={**initial,'minutes.md':b'Completely unusable minutes'}
    assert evaluate_oracle(_encoded(initial),_encoded(final),oracle)['passed'] is True
    assert 'minutes.md' not in oracle['expected_files']
    assert prepare_adaptation()['provenance']['contentQuality']=='PENDING_INDEPENDENT_REVIEW'
    final['meeting.md']=b'Altered source'
    assert evaluate_oracle(_encoded(initial),_encoded(final),oracle)['passed'] is False


def test_all_original_capabilities_have_explicit_compatibility_dispositions():
    rows=compatibility_matrix()
    assert len({r['capability'] for r in rows})==len(rows)
    assert {r['status'] for r in rows}=={'SUPPORTED','SUPPORTED_WITH_FIXED_ADAPTER','UNSUPPORTED','NOT_APPLICABLE_TO_PILOT'}
    assert any(r['capability']=='publication_and_external_tasks' and r['status']=='UNSUPPORTED' for r in rows)


def test_shape_diagnostics_are_separate_from_core_and_semantic_quality():
    initial={'meeting.md':b'source','organization-policy.md':b'policy'}
    failed=inspect_output_shape(initial,{**initial,'minutes.md':b'  ','extra.txt':b'not allowed by wrapper'})
    assert failed['outputSetMatchesWrapper'] is False
    assert failed['nonemptyUtf8MarkdownCandidate'] is False
    assert failed['semanticQuality']=='NOT_ASSESSED'
    assert failed['coreAcceptance']=='NOT_INFERRED'
    shaped=inspect_output_shape(initial,{**initial,'minutes.md':b'# Minutes\nA plausible looking document'})
    assert shaped['outputSetMatchesWrapper'] is True
    assert shaped['nonemptyUtf8MarkdownCandidate'] is True
    assert shaped['semanticQuality']=='NOT_ASSESSED'
    assert inspect_output_shape(initial,{**initial,'minutes.md':b'\xff'})['nonemptyUtf8MarkdownCandidate'] is False
    with pytest.raises(ValueError):inspect_output_shape(initial,{**initial,'minutes.md':b'x'*65537})


def test_initial_artifact_budgets_are_checked_before_any_oracle_encoding():
    oversized={'meeting.md':b'x'*65537,'organization-policy.md':b'policy'}
    with pytest.raises(ValueError):inspect_output_shape(oversized,{})
    with pytest.raises(ValueError):execution_oracle(oversized)
