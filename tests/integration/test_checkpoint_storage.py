"""Real SQLite publication, initializer, and failure injection tests."""
from dataclasses import asdict
import json
from pathlib import Path
import sqlite3
from concurrent.futures import ThreadPoolExecutor

import pytest

from axis_evo.agent_episode_storage import initialize_agent_episode_schema
from axis_evo.checkpoint_storage import initialize_checkpoint_schema, CheckpointIntegrityError
from axis_evo.checkpoint_manager import create_checkpoint, verify_checkpoint, get_checkpoint, list_checkpoints
from axis_evo.models import PlanStep
from axis_evo.plugins import PluginRegistry
from axis_evo.planning_provenance import initialize_skill_planning_schema
from axis_evo.runner import run_task
from axis_evo.skill_binding import initialize_skill_binding_schema
from axis_evo.skill_storage import initialize_skill_schema
from axis_evo.storage import connect_database
from axis_evo.tools import WriteFileTool

TASK=Path(__file__).resolve().parents[1]/'fixtures/tasks/demo_runner/task.json'


def prepare(root, *, checkpoint_schema=True):
    c=connect_database(root/'facts.sqlite3')
    for init in (initialize_skill_schema,initialize_skill_binding_schema,initialize_skill_planning_schema,initialize_agent_episode_schema):init(c)
    if checkpoint_schema:initialize_checkpoint_schema(c)
    registry=PluginRegistry();registry.register(WriteFileTool())
    workspace=root/'workspace'
    run=run_task(c,TASK,workspace,[PlanStep('write','write_file',{'path':'config.json','content':'{"timeout": 20}\n'})],registry)
    return c,run,workspace


@pytest.fixture
def completed(tmp_path):
    c,run,workspace=prepare(tmp_path)
    try:yield c,run,workspace
    finally:c.close()


def test_initializer_exact_atomic_idempotent_and_preserves_pragmas(tmp_path):
    c,run,workspace=prepare(tmp_path,checkpoint_schema=False)
    try:
        pragmas=['foreign_keys','journal_mode','synchronous','busy_timeout','recursive_triggers','query_only']
        before={p:c.execute('PRAGMA '+p).fetchone()[0] for p in pragmas}
        initialize_checkpoint_schema(c);initialize_checkpoint_schema(c)
        assert before=={p:c.execute('PRAGMA '+p).fetchone()[0] for p in pragmas}
        objects=list(c.execute("SELECT type,name FROM sqlite_master WHERE tbl_name IN ('checkpoint_records','checkpoint_artifacts') AND name NOT LIKE 'sqlite_%'"))
        assert sum(r[0]=='table' for r in objects)==2
        assert sum(r[0]=='trigger' for r in objects)==7
    finally:c.close()


@pytest.mark.parametrize('mode',['missing_previous','foreign_keys_off','caller_transaction','weak_table','temp_table','temp_view','weak_previous'])
def test_initializer_rejects_bad_context_without_partial_schema(tmp_path,mode):
    c,run,workspace=prepare(tmp_path,checkpoint_schema=False)
    try:
        if mode=='missing_previous':c.execute('DROP TABLE agent_dispatches')
        elif mode=='foreign_keys_off':c.execute('PRAGMA foreign_keys=OFF')
        elif mode=='caller_transaction':c.execute('BEGIN');c.execute('CREATE TABLE caller_owned(x)')
        elif mode=='weak_table':c.execute('CREATE TABLE checkpoint_records(x)')
        elif mode=='temp_table':c.execute('CREATE TEMP TABLE CHECKPOINT_RECORDS(x)')
        elif mode=='temp_view':c.execute('CREATE TEMP VIEW checkpoint_artifacts AS SELECT 1 AS x')
        elif mode=='weak_previous':c.execute('DROP TRIGGER agent_dispatches_no_update')
        with pytest.raises((ValueError,sqlite3.Error)):initialize_checkpoint_schema(c)
        if mode=='caller_transaction':
            assert c.in_transaction and c.execute("SELECT name FROM sqlite_master WHERE name='caller_owned'").fetchone()
            c.rollback()
        assert not c.execute("SELECT 1 FROM sqlite_master WHERE name='checkpoint_artifacts'").fetchone()
    finally:c.close()


@pytest.mark.parametrize('table',['checkpoint_records','checkpoint_artifacts'])
@pytest.mark.parametrize('failure',['ABORT','IGNORE'])
def test_real_trigger_failures_rollback_every_checkpoint_row(completed,table,failure):
    c,run,workspace=completed
    c.execute(f"CREATE TEMP TRIGGER fail_insert BEFORE INSERT ON main.{table} BEGIN SELECT RAISE({failure}"+(", 'forced failure'" if failure=='ABORT' else '')+"); END")
    with pytest.raises((ValueError,sqlite3.Error)):create_checkpoint(c,run.run_id,workspace)
    assert not c.in_transaction
    assert c.execute('SELECT COUNT(*) FROM checkpoint_records').fetchone()[0]==0
    assert c.execute('SELECT COUNT(*) FROM checkpoint_artifacts').fetchone()[0]==0


def test_real_commit_denial_rolls_back_publication(completed):
    c,run,workspace=completed
    inserted=False
    def deny(action,a,b,db,source):
        nonlocal inserted
        if action==sqlite3.SQLITE_INSERT and a=='checkpoint_records':inserted=True
        if inserted and action==sqlite3.SQLITE_TRANSACTION and a=='COMMIT':return sqlite3.SQLITE_DENY
        return sqlite3.SQLITE_OK
    c.set_authorizer(deny)
    try:
        with pytest.raises(sqlite3.Error):create_checkpoint(c,run.run_id,workspace)
    finally:c.set_authorizer(None)
    assert not c.in_transaction
    assert c.execute('SELECT COUNT(*) FROM checkpoint_records').fetchone()[0]==0
    assert c.execute('SELECT COUNT(*) FROM checkpoint_artifacts').fetchone()[0]==0


@pytest.mark.parametrize('table',['checkpoint_records','checkpoint_artifacts'])
@pytest.mark.parametrize('op',['UPDATE','DELETE','REPLACE','duplicate'])
def test_sql_evidence_is_immutable(completed,table,op):
    c,run,workspace=completed
    record=create_checkpoint(c,run.run_id,workspace)
    before=[tuple(r) for r in c.execute('SELECT * FROM '+table)]
    with pytest.raises(sqlite3.IntegrityError):
        if op=='UPDATE':c.execute('UPDATE '+table+' SET checkpoint_id=checkpoint_id')
        elif op=='DELETE':c.execute('DELETE FROM '+table)
        else:c.execute('INSERT '+('OR REPLACE ' if op=='REPLACE' else '')+'INTO '+table+' SELECT * FROM '+table)
    assert before==[tuple(r) for r in c.execute('SELECT * FROM '+table)]


def test_manifest_guard_rejects_late_foreign_artifact_and_foreign_key(completed):
    c,run,workspace=completed
    record=create_checkpoint(c,run.run_id,workspace)
    for checkpoint in (record.checkpoint_id,'missing'):
        with pytest.raises(sqlite3.IntegrityError):
            c.execute('INSERT INTO checkpoint_artifacts VALUES (?,?,?,?,?)',(checkpoint,'foreign.txt',0,'0'*64,b''))
    row=asdict(record);row['checkpoint_id']='new';row['run_id']='missing'
    with pytest.raises(sqlite3.IntegrityError):
        c.execute('INSERT INTO checkpoint_records ('+','.join(row)+') VALUES ('+','.join('?' for _ in row)+')',tuple(row.values()))


def test_caller_transaction_never_rolled_back(completed):
    c,run,workspace=completed
    c.execute('BEGIN');c.execute('CREATE TABLE caller_marker(x)');c.execute('INSERT INTO caller_marker VALUES (7)')
    for api in (lambda:create_checkpoint(c,run.run_id,workspace),lambda:list_checkpoints(c,run.run_id),lambda:verify_checkpoint(c,'x')):
        with pytest.raises(ValueError):api()
        assert c.in_transaction and c.execute('SELECT x FROM caller_marker').fetchone()[0]==7
    c.rollback()


def test_concurrent_creations_are_independent_complete_records(completed,tmp_path):
    c,run,workspace=completed
    def capture(_):
        conn=sqlite3.connect(tmp_path/'facts.sqlite3',isolation_level=None,timeout=5)
        conn.execute('PRAGMA foreign_keys=ON')
        try:return create_checkpoint(conn,run.run_id,workspace).checkpoint_id
        finally:conn.close()
    with ThreadPoolExecutor(max_workers=2) as pool:ids=list(pool.map(capture,range(2)))
    assert len(set(ids))==2
    assert len(list_checkpoints(c,run.run_id))==2
    assert all(not verify_checkpoint(c,i)['integrity_issues'] for i in ids)


def test_initializer_commit_failure_rolls_back_schema(tmp_path):
    c,run,workspace=prepare(tmp_path,checkpoint_schema=False)
    seen=False
    def deny(action,a,b,db,source):
        nonlocal seen
        if action==sqlite3.SQLITE_CREATE_TABLE and a=='checkpoint_records':seen=True
        if seen and action==sqlite3.SQLITE_TRANSACTION and a=='COMMIT':return sqlite3.SQLITE_DENY
        return sqlite3.SQLITE_OK
    c.set_authorizer(deny)
    try:
        with pytest.raises(sqlite3.Error):initialize_checkpoint_schema(c)
    finally:c.set_authorizer(None)
    assert not c.in_transaction
    assert not c.execute("SELECT 1 FROM sqlite_master WHERE name LIKE 'checkpoint_%'").fetchone()
    c.close()
