"""Visible namespace changes must not depend on filesystem timestamp resolution."""
from pathlib import Path
import stat
import pytest
from axis_evo import checkpoint_manager as manager

def test_directory_entry_change_rejected_when_stat_timestamps_are_unchanged(tmp_path,monkeypatch):
    (tmp_path/'original').write_bytes(b'original')
    fingerprint=manager._fingerprint
    def coarse(info):
        result=fingerprint(info)
        return result[:4]+(0,0,0) if stat.S_ISDIR(info.st_mode) else result
    monkeypatch.setattr(manager,'_fingerprint',coarse)
    iterdir=Path.iterdir
    def changed(path):
        children=list(iterdir(path))
        if path==tmp_path:(path/'late-file').write_bytes(b'late')
        return iter(children)
    monkeypatch.setattr(Path,'iterdir',changed)
    with pytest.raises(ValueError,match='Directory changed'):
        manager._capture_workspace(tmp_path)

def test_stable_directory_with_coarse_timestamps_still_captures(tmp_path,monkeypatch):
    (tmp_path/'original').write_bytes(b'original')
    fingerprint=manager._fingerprint
    def coarse(info):
        result=fingerprint(info)
        return result[:4]+(0,0,0) if stat.S_ISDIR(info.st_mode) else result
    monkeypatch.setattr(manager,'_fingerprint',coarse)
    _,artifacts=manager._capture_workspace(tmp_path)
    assert artifacts=={'original':b'original'}
