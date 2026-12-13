from pathlib import Path
import sys

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from fixtures import research_support
from axis_evo.research_dataset import load_research_dataset, load_research_case
from axis_evo.skill_evolution_storage import digest


def test_real_holdout_bytes_are_never_opened_during_development_manifest_load(tmp_path, monkeypatch):
    root, manifest = research_support.dataset(tmp_path / 'dataset')
    manifest['data_status'] = 'RESEARCH_DATA'
    research_support.write_json(root / 'dataset.json', {'manifest': manifest, 'dataset_manifest_sha256': digest(manifest)})
    real_read = Path.read_bytes
    real_open = Path.open
    opened = []
    def guarded(path):
        assert not any(part.startswith('final_holdout_') for part in path.parts), 'Formal holdout bytes were opened'
        opened.append(path)
        return real_read(path)
    monkeypatch.setattr(Path, 'read_bytes', guarded)
    def guarded_open(path, *args, **kwargs):
        assert not any(part.startswith('final_holdout_') for part in path.parts), 'Formal holdout file was opened'
        opened.append(path)
        return real_open(path, *args, **kwargs)
    monkeypatch.setattr(Path, 'open', guarded_open)
    dataset = load_research_dataset(root, 'dataset.json')
    target = next(case for case in manifest['cases'] if case['case_role'] == 'FINAL_HOLDOUT')
    with pytest.raises(ValueError, match='holdout'):
        load_research_case(dataset, target['case_id'])
    assert opened
