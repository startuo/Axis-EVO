"""Dataset identities and leakage boundaries use real files and canonical hashes."""
import copy
from pathlib import Path
import sys

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from fixtures import research_support as support
from axis_evo.research_dataset import load_research_dataset, load_research_case
from axis_evo.skill_trust_storage import digest


def rewrite(root, manifest):
    support.write_json(root / 'dataset.json', {'manifest': manifest, 'dataset_manifest_sha256': digest(manifest)})


def test_dataset_verifies_task_seed_oracle_and_separates_families(tmp_path):
    root, manifest = support.dataset(tmp_path / 'data')
    data = load_research_dataset(root, 'dataset.json')
    assert data.manifest_sha256 == digest(manifest)
    case = load_research_case(data, manifest['cases'][0]['case_id'])
    assert case['definition']['initial_files']['config.txt']
    assert case['seed_manifest_sha256'] == manifest['cases'][0]['seed_manifest_sha256']
    data.data['cases'].clear()
    assert len(data.data['cases']) == 6


@pytest.mark.parametrize('field', ['task_spec_sha256', 'seed_manifest_sha256', 'oracle_sha256'])
def test_dataset_rejects_mismatching_private_content_hash(tmp_path, field):
    root, manifest = support.dataset(tmp_path / 'data')
    manifest['cases'][0][field] = '0' * 64
    rewrite(root, manifest)
    with pytest.raises(ValueError, match='identity|digest'):
        load_research_dataset(root, 'dataset.json')


@pytest.mark.parametrize('field,value', [('task_spec_path', '../outside.json'),
    ('oracle_path', 'C:/private/oracle.json'), ('seed_path', '//host/seed'),
    ('case_role', 'UNDECLARED'), ('allowed_tools', ['run_tests'])])
def test_dataset_rejects_unsafe_or_unsupported_contract(tmp_path, field, value):
    root, manifest = support.dataset(tmp_path / 'data')
    manifest['cases'][0][field] = value
    rewrite(root, manifest)
    with pytest.raises(ValueError):
        load_research_dataset(root, 'dataset.json')


def test_dataset_rejects_role_family_overlap(tmp_path):
    root, manifest = support.dataset(tmp_path / 'data')
    manifest['cases'][2]['task_family'] = manifest['cases'][0]['task_family']
    rewrite(root, manifest)
    with pytest.raises(ValueError, match='family'):
        load_research_dataset(root, 'dataset.json')


def test_changed_seed_and_oracle_are_not_normalized(tmp_path):
    root, manifest = support.dataset(tmp_path / 'data')
    data = load_research_dataset(root, 'dataset.json')
    (root / manifest['cases'][0]['seed_path'] / 'config.txt').write_bytes(b'changed')
    with pytest.raises(ValueError, match='identity|digest'):
        load_research_case(data, manifest['cases'][0]['case_id'])


def test_dataset_duplicate_json_keys_are_rejected(tmp_path):
    root, _ = support.dataset(tmp_path / 'data')
    (root / 'dataset.json').write_text('{"manifest":{},"manifest":{},"dataset_manifest_sha256":"x"}', encoding='utf-8')
    with pytest.raises(ValueError):
        load_research_dataset(root, 'dataset.json')
