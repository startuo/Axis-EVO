"""Exact captured bytes, safe bounded paths, and deterministic manifests."""
import hashlib
import json
import os
from pathlib import Path

import pytest
from axis_evo.checkpoint_manager import _capture_workspace, _manifest, ControlledCaptureBoundary
from axis_evo.checkpoint_storage import MAX_FILE_BYTES, MAX_ENTRIES


def test_manifest_uses_actual_bytes_and_preserves_empty_directories(tmp_path):
    (tmp_path/'empty').mkdir();(tmp_path/'a').write_bytes(b'a\r\nb\x00\xff')
    text,blobs=_capture_workspace(tmp_path)
    assert blobs=={'a':b'a\r\nb\x00\xff'}
    assert json.loads(text)['entries']==[{'path':'a','type':'file','size_bytes':6,'sha256':hashlib.sha256(blobs['a']).hexdigest()}, {'path':'empty','type':'directory'}]
    assert _capture_workspace(tmp_path)==(text,blobs)


@pytest.mark.parametrize('path',['../outside','..\\outside','/absolute','C:\\host','\\\\host\\share','NUL','a/../b','a\\b','./a','a//b'])
def test_manifest_rejects_unsafe_or_noncanonical_paths(path):
    text=json.dumps({'schema_version':1,'entries':[{'path':path,'type':'directory'}]},sort_keys=True,separators=(',',':'))
    with pytest.raises(ValueError):_manifest(text)


@pytest.mark.parametrize('kind',['duplicate','missing_parent','wrong_hash','oversized','wrong_version'])
def test_manifest_rejects_corrupted_structure(kind):
    entries=[{'path':'a','type':'directory'}]
    if kind=='duplicate':entries*=2
    elif kind=='missing_parent':entries=[{'path':'absent/a','type':'directory'}]
    elif kind in ('wrong_hash','oversized'):entries=[{'path':'a','type':'file','size_bytes':MAX_FILE_BYTES+1 if kind=='oversized' else 1,'sha256':'BAD' if kind=='wrong_hash' else 'a'*64}]
    text=json.dumps({'schema_version':True if kind=='wrong_version' else 1,'entries':entries},sort_keys=True,separators=(',',':'))
    with pytest.raises(ValueError):_manifest(text)


def test_oversized_file_rejected(tmp_path):
    (tmp_path/'large').write_bytes(b'x'*(MAX_FILE_BYTES+1))
    with pytest.raises(ValueError,match='byte limit'):_capture_workspace(tmp_path)


def test_total_byte_limit_rejected(tmp_path):
    (tmp_path/'a').write_bytes(b'x'*MAX_FILE_BYTES);(tmp_path/'b').write_bytes(b'x')
    with pytest.raises(ValueError,match='byte limit'):_capture_workspace(tmp_path)


def test_entry_limit_rejected(tmp_path):
    for n in range(MAX_ENTRIES+1):(tmp_path/f'd{n:04}').mkdir()
    with pytest.raises(ValueError,match='entry limit'):_capture_workspace(tmp_path)


def test_hard_link_rejected(tmp_path):
    (tmp_path/'outside').write_bytes(b'x');(tmp_path/'work').mkdir()
    os.link(tmp_path/'outside',tmp_path/'work'/'alias')
    with pytest.raises(ValueError,match='hard-linked'):_capture_workspace(tmp_path/'work')


@pytest.mark.parametrize('kind',['external_file','internal_file','ancestor'])
def test_symlink_capture_rejected(tmp_path,kind):
    (tmp_path/'outside').write_bytes(b'x');(tmp_path/'work').mkdir()
    try:
        if kind=='ancestor':
            (tmp_path/'alias').symlink_to(tmp_path/'work',target_is_directory=True)
            target=tmp_path/'alias'
        else:
            (tmp_path/'work'/'link').symlink_to(tmp_path/'outside')
            target=tmp_path/'work'
    except OSError as error:pytest.skip('Symlink creation unavailable: '+str(error))
    with pytest.raises(ValueError):_capture_workspace(target)


def test_fifo_rejected_without_blocking(tmp_path):
    if not hasattr(os,'mkfifo'):pytest.skip('POSIX FIFO is unavailable on Windows')
    os.mkfifo(tmp_path/'fifo')
    with pytest.raises(ValueError,match='regular'):_capture_workspace(tmp_path)


def test_visible_file_change_detected(tmp_path,monkeypatch):
    import axis_evo.checkpoint_manager as module
    path=tmp_path/'a';path.write_bytes(b'before')
    original=module.os.fstat;calls=0
    def changed(fd):
        nonlocal calls
        calls+=1
        if calls==2:path.write_bytes(b'after-change')
        return original(fd)
    monkeypatch.setattr(module.os,'fstat',changed)
    with pytest.raises(ValueError,match='changed'):_capture_workspace(tmp_path)


def test_visible_directory_change_detected(tmp_path,monkeypatch):
    path=tmp_path/'a';path.write_bytes(b'x')
    original=Path.iterdir
    def changed(self):
        result=list(original(self))
        if self==tmp_path:(self/'new').write_bytes(b'added')
        return iter(result)
    monkeypatch.setattr(Path,'iterdir',changed)
    with pytest.raises(ValueError,match='Directory changed'):_capture_workspace(tmp_path)


@pytest.mark.parametrize('kind',['root','ancestor','entry'])
def test_windows_junction_rejected(tmp_path,kind):
    import subprocess
    if os.name!='nt':pytest.skip('Windows junction experiment is Windows-specific')
    real=tmp_path/'real';real.mkdir();(real/'file').write_bytes(b'x')
    work=tmp_path/'work';work.mkdir()
    alias=work/'alias'
    child=subprocess.run(['cmd','/c','mklink','/J',str(alias),str(real)],capture_output=True)
    if child.returncode:pytest.skip('Windows junction creation unavailable')
    try:
        target=alias if kind=='root' else (alias/'nested' if kind=='ancestor' else work)
        if kind=='ancestor':(real/'nested').mkdir()
        with pytest.raises(ValueError):_capture_workspace(target)
    finally:os.rmdir(alias)
