import hashlib

import pytest

from axis_evo.research_comparison import prepare_comparison


def sha(value):
    return hashlib.sha256(value.encode()).hexdigest()


def cases():
    result = []
    for role, size in [('DEVELOPMENT', 12), ('GATE', 8), ('EVALUATION', 24)]:
        for i in range(size):
            key = role+str(i)
            result.append({'case_id': key, 'semantic_cluster': 'synthetic-cluster-'+key,
                'source_sha256': sha(key), 'origin_sha256': sha('synthetic-origin-'+key),
                'policy_sha256': sha('fixed policy'), 'reference_sha256': sha('reference-'+key),
                'role': role, 'development_block': i//2+1 if role == 'DEVELOPMENT' else None})
    return result


def prepare(value, **kwargs):
    return prepare_comparison(value, exposed_source_hashes=[sha('old source')],
        exposed_origin_hashes=[sha('old origin')], **kwargs)


def test_schedule_is_input_order_independent_and_preserves_direct_refinement_dependencies():
    first, second = prepare(cases()), prepare(list(reversed(cases())))
    assert first == second
    manifest = first['manifest']
    slots = manifest['slots']
    assert len(slots) == 488
    positions = {s['slot_id']: i for i, s in enumerate(slots)}
    for slot in slots:
        if slot['depends_on']:
            assert positions[slot['depends_on']] < positions[slot['slot_id']]
            parent = slots[positions[slot['depends_on']]]
            assert parent['case_id'] == slot['case_id'] and parent['arm'] == 'S0'
    assert sum(s['phase'] == 'GATE' for s in slots) == 104
    assert sum(s['phase'] == 'EVALUATION' for s in slots) == 360
    assert manifest['status'] == 'PROPOSAL_NOT_AUTHORIZED'
    assert manifest['semantic_independence'] == 'PENDING'


@pytest.mark.parametrize('attack', ['rename', 'same_origin', 'same_cluster', 'exposed', 'old_origin', 'holdout', 'block_leak', 'policy_drift'])
def test_surface_renaming_or_role_changes_cannot_manufacture_independence(attack):
    value = cases()
    if attack == 'rename':
        value[-1]['source_sha256'] = value[0]['source_sha256']
    elif attack == 'same_origin':
        value[-1]['origin_sha256'] = value[0]['origin_sha256']
    elif attack == 'same_cluster':
        value[-1]['semantic_cluster'] = value[0]['semantic_cluster']
    elif attack == 'exposed':
        value[-1]['source_sha256'] = sha('old source')
    elif attack == 'old_origin':
        value[-1]['origin_sha256'] = sha('old origin')
    elif attack == 'holdout':
        value[-1]['role'] = 'FINAL_HOLDOUT'
    elif attack == 'block_leak':
        value[-1]['development_block'] = 1
    else:
        value[-1]['policy_sha256'] = sha('more favorable policy')
    with pytest.raises(ValueError):
        prepare(value)


def test_attestation_does_not_authorize_transport_or_replace_pending_human_reference():
    result = prepare(cases(), semantic_review_record_sha256=sha('test-only mock human record'))
    assert result['manifest']['status'] == 'PROPOSAL_NOT_AUTHORIZED'
    assert result['manifest']['human_reference_review'] == 'PENDING'
    assert result['manifest']['outcomes'] == 'NOT_RUN'
