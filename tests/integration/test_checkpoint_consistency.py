"""Historical anchor corruption and current-state difference are separate."""
from dataclasses import FrozenInstanceError
import hashlib
import json
import sqlite3

import pytest
from test_checkpoint_storage import completed, prepare
from axis_evo.checkpoint_manager import create_checkpoint, get_checkpoint, list_checkpoints, verify_checkpoint


def corrupt(c,table,sql,args=()):
    guards=list(c.execute("SELECT name,sql FROM sqlite_master WHERE type='trigger' AND tbl_name=?",(table,)))
    c.execute('PRAGMA foreign_keys=OFF');c.execute('PRAGMA ignore_check_constraints=ON')
    for name,_ in guards:c.execute('DROP TRIGGER '+name)
    c.execute(sql,args)
    for _,ddl in guards:c.execute(ddl)
    c.execute('PRAGMA ignore_check_constraints=OFF');c.execute('PRAGMA foreign_keys=ON')


def test_query_only_verification_and_record_immutability(completed):
    c,run,workspace=completed
    record=create_checkpoint(c,run.run_id,workspace)
    with pytest.raises(FrozenInstanceError):record.run_id='wrong'
    tables=[r[0] for r in c.execute("SELECT name FROM sqlite_master WHERE type='table'")]
    before={t:[tuple(r) for r in c.execute('SELECT * FROM '+t+' ORDER BY 1')] for t in tables}
    schema=list(c.execute('SELECT * FROM sqlite_master ORDER BY name'))
    files={p.relative_to(workspace).as_posix():p.read_bytes() for p in workspace.rglob('*') if p.is_file()}
    c.execute('PRAGMA query_only=ON')
    a=verify_checkpoint(c,record.checkpoint_id,compare_workspace=True)
    assert a==verify_checkpoint(c,record.checkpoint_id,compare_workspace=True)
    assert not a['integrity_issues'] and a['current_workspace_difference']['status']=='MATCH'
    assert get_checkpoint(c,record.checkpoint_id)==record
    assert list_checkpoints(c,run.run_id)==[record]
    assert before=={t:[tuple(r) for r in c.execute('SELECT * FROM '+t+' ORDER BY 1')] for t in tables}
    assert schema==list(c.execute('SELECT * FROM sqlite_master ORDER BY name'))
    assert files=={p.relative_to(workspace).as_posix():p.read_bytes() for p in workspace.rglob('*') if p.is_file()}


def test_workspace_change_does_not_corrupt_stored_snapshot(completed):
    c,run,workspace=completed
    record=create_checkpoint(c,run.run_id,workspace)
    (workspace/'config.json').write_bytes(b'external later change')
    result=verify_checkpoint(c,record.checkpoint_id,compare_workspace=True)
    assert not result['integrity_issues']
    assert result['current_workspace_difference']=={'status':'DIFFERENT','paths':['config.json']}


@pytest.mark.parametrize('field,value',[
    ('event_prefix_sha256','0'*64),('task_spec_sha256','0'*64),('workspace_manifest_sha256','0'*64),
    ('snapshot_sha256','0'*64),('run_id','missing'),('event_cursor_seq',999),('schema_version',2),
    ('workspace_manifest_json','{}'),('snapshot_json','{}'),('plan_sha256','0'*64),
    ('skill_id','wrong'),('captured_at',''),('checkpoint_kind','OTHER'),('workspace_root','relative')])
def test_corrupted_checkpoint_metadata_is_never_normalized(completed,field,value):
    c,run,workspace=completed
    record=create_checkpoint(c,run.run_id,workspace)
    corrupt(c,'checkpoint_records','UPDATE checkpoint_records SET '+field+'=? WHERE checkpoint_id=?',(value,record.checkpoint_id))
    result=verify_checkpoint(c,record.checkpoint_id)
    assert result['integrity_issues']
    with pytest.raises(ValueError):get_checkpoint(c,record.checkpoint_id)


@pytest.mark.parametrize('kind',['blob','hash','missing','extra'])
def test_corrupted_artifact_set_detected(completed,kind):
    c,run,workspace=completed
    record=create_checkpoint(c,run.run_id,workspace)
    if kind=='blob':sql="UPDATE checkpoint_artifacts SET content=zeroblob(size_bytes)"
    elif kind=='hash':sql="UPDATE checkpoint_artifacts SET sha256='"+'0'*64+"'"
    elif kind=='missing':sql='DELETE FROM checkpoint_artifacts'
    else:sql="INSERT INTO checkpoint_artifacts VALUES ('"+record.checkpoint_id+"','extra',0,'"+'0'*64+"',X'')"
    corrupt(c,'checkpoint_artifacts',sql)
    assert verify_checkpoint(c,record.checkpoint_id)['checks']['artifact_snapshot_integrity']['status']=='INVALID'


def test_changed_historical_event_invalidates_prefix(completed):
    c,run,workspace=completed
    record=create_checkpoint(c,run.run_id,workspace)
    c.execute("UPDATE events SET payload_json='{}' WHERE run_id=? AND seq=1",(run.run_id,))
    result=verify_checkpoint(c,record.checkpoint_id)
    assert result['checks']['event_prefix_integrity']['status']=='INVALID'


def test_workspace_must_match_recorded_run(completed,tmp_path):
    c,run,workspace=completed
    other=tmp_path/'other';other.mkdir()
    with pytest.raises(ValueError,match='bound'):create_checkpoint(c,run.run_id,other)
    assert not list_checkpoints(c,run.run_id)


def test_capture_rejects_visible_database_change_between_samples(completed,monkeypatch):
    import axis_evo.checkpoint_manager as module
    from axis_evo.storage import append_event
    c,run,workspace=completed
    original=module._capture_workspace;calls=0
    def changed(root):
        nonlocal calls
        data=original(root);calls+=1
        if calls==1:append_event(c,run.run_id,'RUN_INTERRUPTED',{'reason':'test-only concurrent evidence'})
        return data
    monkeypatch.setattr(module,'_capture_workspace',changed)
    with pytest.raises(ValueError,match='evidence changed'):create_checkpoint(c,run.run_id,workspace)
    assert not list_checkpoints(c,run.run_id)


def test_capture_rejects_database_mutation_during_publication(completed):
    c,run,workspace=completed
    before=c.execute('SELECT model_plugin FROM runs WHERE run_id=?',(run.run_id,)).fetchone()[0]
    c.execute("CREATE TEMP TRIGGER mutate_run AFTER INSERT ON main.checkpoint_records BEGIN UPDATE runs SET model_plugin='corrupted' WHERE run_id=NEW.run_id; END")
    with pytest.raises(ValueError,match='during publication'):create_checkpoint(c,run.run_id,workspace)
    assert c.execute('SELECT model_plugin FROM runs WHERE run_id=?',(run.run_id,)).fetchone()[0]==before
    assert not list_checkpoints(c,run.run_id)


def test_unresolved_intent_cannot_be_certified(tmp_path):
    import sys
    from pathlib import Path
    sys.path.insert(0,str(Path(__file__).resolve().parents[1]/'fault_injection'))
    from harness import run_fault_case
    from axis_evo.checkpoint_manager import ControlledCaptureBoundary
    root=tmp_path/'fault';result=run_fault_case(root,'F2')
    c=sqlite3.connect(root/'facts.sqlite3',isolation_level=None);c.execute('PRAGMA foreign_keys=ON')
    try:
        count=c.execute('SELECT COUNT(*) FROM checkpoint_records').fetchone()[0]
        cursor=c.execute('SELECT MAX(seq) FROM events').fetchone()[0]
        with pytest.raises(ValueError,match='Unresolved TOOL_INTENT'):
            create_checkpoint(c,'fault_run',root/'workspace',capture_boundary=ControlledCaptureBoundary('fault_run',cursor,'claimed'))
        assert c.execute('SELECT COUNT(*) FROM checkpoint_records').fetchone()[0]==count
    finally:c.close()


@pytest.mark.parametrize('boundary',['missing','wrong_run','wrong_cursor','blank_exclusion'])
def test_running_step_confirmation_requires_exact_trusted_barrier(tmp_path,boundary):
    import sys
    from pathlib import Path
    sys.path.insert(0,str(Path(__file__).resolve().parents[1]/'fault_injection'))
    from harness import run_fault_case
    from axis_evo.checkpoint_manager import ControlledCaptureBoundary
    root=tmp_path/'fault';run_fault_case(root,'F5')
    c=sqlite3.connect(root/'facts.sqlite3',isolation_level=None);c.execute('PRAGMA foreign_keys=ON')
    try:
        cursor=c.execute('SELECT MAX(seq) FROM events').fetchone()[0]
        value=None if boundary=='missing' else ControlledCaptureBoundary('wrong' if boundary=='wrong_run' else 'fault_run',cursor+1 if boundary=='wrong_cursor' else cursor,'' if boundary=='blank_exclusion' else 'exclusive')
        with pytest.raises(ValueError):create_checkpoint(c,'fault_run',root/'workspace',capture_boundary=value)
        assert c.execute('SELECT COUNT(*) FROM checkpoint_records').fetchone()[0]==1
    finally:c.close()


def test_read_guard_rejects_weak_old_schema_without_migrating(completed):
    c,run,workspace=completed
    record=create_checkpoint(c,run.run_id,workspace)
    c.execute('DROP INDEX idx_events_run')
    c.execute('PRAGMA query_only=ON')
    with pytest.raises(ValueError,match='prior schemas'):verify_checkpoint(c,record.checkpoint_id)
    assert not c.execute("SELECT 1 FROM sqlite_master WHERE name='idx_events_run'").fetchone()


def test_capture_rejects_noncanonical_recorded_workspace_before_publication(completed):
    c,run,workspace=completed
    c.execute('UPDATE runs SET workspace_path=? WHERE run_id=?',(str(workspace/'..'/'workspace'),run.run_id))
    with pytest.raises(ValueError,match='bound'):create_checkpoint(c,run.run_id,workspace)
    assert not list_checkpoints(c,run.run_id)


@pytest.mark.parametrize('kind',['card_hash','plan_hash','approved_hash','missing_version','binding_hash'])
def test_checkpoint_reports_corrupted_exact_skill_and_plan(tmp_path,kind):
    import sys
    from pathlib import Path
    sys.path.insert(0,str(Path(__file__).resolve().parents[1]/'fault_injection'))
    from harness import run_fault_case
    root=tmp_path/'fault';r=run_fault_case(root,'F0')
    c=sqlite3.connect(root/'facts.sqlite3',isolation_level=None)
    c.row_factory=sqlite3.Row
    try:
        if kind=='card_hash':corrupt(c,'skill_versions',"UPDATE skill_versions SET card_sha256=?",('0'*64,))
        elif kind=='plan_hash':corrupt(c,'plan_proposals',"UPDATE plan_proposals SET plan_sha256=?",('0'*64,))
        elif kind=='approved_hash':corrupt(c,'plan_run_links',"UPDATE plan_run_links SET approved_plan_sha256=?",('0'*64,))
        elif kind=='missing_version':corrupt(c,'skill_versions','DELETE FROM skill_versions')
        else:corrupt(c,'skill_invocation_bindings','UPDATE skill_invocation_bindings SET arguments_sha256=?',('0'*64,))
        report=verify_checkpoint(c,r['checkpoint_id'])
        assert report['integrity_issues']
        if kind in ('card_hash','missing_version','binding_hash'):assert report['checks']['skill_reference_integrity']['status']=='INVALID'
        else:assert report['checks']['plan_provenance_integrity']['status']=='INVALID'
    finally:c.close()


def test_prebound_unstarted_invocation_is_rejected_before_checkpoint(tmp_path):
    import sys
    from pathlib import Path
    sys.path.insert(0,str(Path(__file__).resolve().parents[1]/'fault_injection'))
    from harness import run_fault_case
    from axis_evo.checkpoint_manager import ControlledCaptureBoundary
    from axis_evo.skill_binding import record_skill_invocation_binding
    from axis_evo.planning_provenance import get_plan_proposal
    root=tmp_path/'fault';r=run_fault_case(root,'F5')
    c=sqlite3.connect(root/'facts.sqlite3',isolation_level=None);c.execute('PRAGMA foreign_keys=ON')
    try:
        proposal_id=c.execute('SELECT proposal_id FROM plan_proposals').fetchone()[0]
        p=get_plan_proposal(c,proposal_id)
        record_skill_invocation_binding(c,'fault_run','prebound',p.plan[1],p.skill_ref)
        with pytest.raises(ValueError,match='Unstarted Skill binding'):
            create_checkpoint(c,'fault_run',root/'workspace',capture_boundary=ControlledCaptureBoundary('fault_run',r['checkpoint_cursor'],'exclusive-before-next-step'))
        assert c.execute('SELECT COUNT(*) FROM checkpoint_records').fetchone()[0]==1
        assert not verify_checkpoint(c,r['checkpoint_id'])['integrity_issues']
    finally:c.close()
