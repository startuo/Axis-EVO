from concurrent.futures import ThreadPoolExecutor
import hashlib
import json
from pathlib import Path
import sqlite3
import subprocess
import sys
from threading import Barrier

import pytest

from axis_evo.events import EventType
from axis_evo.hashing import canonical_json_bytes
from axis_evo.models import PlanStep
from axis_evo.skill_binding import (
    initialize_skill_binding_schema, inspect_skill_trace, preflight_skill_binding,
    record_skill_invocation_binding,
)
from axis_evo.skill_card import SkillRef
from axis_evo.skill_manager import SkillManager
from axis_evo.skill_storage import initialize_skill_schema
from axis_evo.storage import append_event, connect_database, create_run


@pytest.fixture
def context(database, task_spec, tmp_path):
    initialize_skill_schema(database)
    initialize_skill_binding_schema(database)
    manager = SkillManager(database)
    card = manager.create_version("config.edit", name="Edit", description="", instructions="Data, not executed",
                                  allowed_tools=["read_file", "write_file", "patch_file"])
    manager.promote(card.skill_id, 1, "SHADOW")
    manager.promote(card.skill_id, 1, "TRUSTED")
    workspace = tmp_path / "workspace"
    workspace.mkdir()
    create_run(database, task_spec, workspace, "explicit_plan", run_id="run_bound")
    return card, PlanStep("step_1", "read_file", {"path": "config.json"}), workspace


def _facts(connection):
    tables = [row[0] for row in connection.execute("SELECT name FROM sqlite_master WHERE type='table' AND name NOT LIKE 'sqlite_%' ORDER BY name")]
    return {name: tuple(tuple(row) for row in connection.execute(f"SELECT * FROM {name} ORDER BY 1,2")) for name in tables}


def _catalog(connection):
    return tuple(tuple(row) for row in connection.execute("SELECT * FROM sqlite_master ORDER BY name"))


def _settings(connection):
    return tuple(connection.execute(f"PRAGMA {name}").fetchone()[0] for name in
                 ("foreign_keys", "journal_mode", "synchronous", "busy_timeout", "recursive_triggers"))


def _values(card, step, **changes):
    values = {"run_id": "run_bound", "tool_call_id": "call_1", "step_id": step.step_id,
              "tool_name": step.tool_name, "arguments_sha256": hashlib.sha256(canonical_json_bytes(step.arguments)).hexdigest(),
              "skill_id": card.skill_id, "skill_version": card.skill_version,
              "card_sha256": hashlib.sha256(card.canonical_bytes()).hexdigest(),
              "bound_state": "TRUSTED", "bound_at": "metadata only"}
    values.update(changes)
    return values


def _raw(connection, values, prefix="INSERT"):
    return connection.execute(f"""{prefix} INTO skill_invocation_bindings
        (run_id,tool_call_id,step_id,tool_name,arguments_sha256,skill_id,skill_version,card_sha256,bound_state,bound_at)
        VALUES (?,?,?,?,?,?,?,?,?,?)""", tuple(values.values()))


def _event(connection, step, kind, *, call="call_1", **changes):
    if kind == "STEP_PLANNED":
        payload = {"tool_name": step.tool_name, "arguments": step.arguments}
    elif kind == "TOOL_INTENT":
        payload = {"tool_name": step.tool_name, "arguments": step.arguments, "mutating": False, "targets": []}
    else:
        payload = {"tool_name": step.tool_name, "status": "FAILED", "message": "Reported failure", "duration_ms": 1, "result": {}}
    payload.update(changes)
    return append_event(connection, "run_bound", kind, payload, step_id=step.step_id, tool_call_id=call)


def test_explicit_binding_initialization_is_atomic_idempotent_and_preserves_old_schema(database, task_spec, tmp_path):
    before, settings, factory = _catalog(database), _settings(database), database.row_factory
    with pytest.raises(ValueError, match="001 and 002"):
        initialize_skill_binding_schema(database)
    assert _catalog(database) == before
    initialize_skill_schema(database)
    second = _catalog(database)
    initialize_skill_binding_schema(database)
    assert not database.in_transaction
    assert "WITHOUT ROWID" in database.execute("SELECT sql FROM sqlite_master WHERE name='skill_invocation_bindings'").fetchone()[0]
    assert len(list(database.execute("SELECT name FROM sqlite_master WHERE type='trigger' AND tbl_name='skill_invocation_bindings'"))) == 3
    assert all(row in _catalog(database) for row in second)
    initialized = _catalog(database)
    initialize_skill_binding_schema(database)
    initialize_skill_schema(database)
    assert _catalog(database) == initialized
    assert _settings(database) == settings and database.row_factory is factory


@pytest.mark.parametrize("weak", ["table", "view", "trigger"])
def test_initializer_rejects_existing_weakened_schema_without_partial_ddl(database, weak):
    initialize_skill_schema(database)
    if weak == "table":
        database.execute("CREATE TABLE skill_invocation_bindings(run_id TEXT,tool_call_id TEXT)")
    elif weak == "view":
        database.execute("CREATE VIEW skill_invocation_bindings AS SELECT 1")
    else:
        initialize_skill_binding_schema(database)
        database.execute("DROP TRIGGER skill_bindings_no_update")
        database.execute("CREATE TRIGGER skill_bindings_no_update BEFORE UPDATE ON skill_invocation_bindings BEGIN SELECT 1; END")
    before = _catalog(database)
    with pytest.raises(sqlite3.Error):
        initialize_skill_binding_schema(database)
    assert _catalog(database) == before and not database.in_transaction


def test_initializer_json1_requirement_is_explicit_and_does_not_weaken_schema(database):
    initialize_skill_schema(database)
    before = _catalog(database)
    def unavailable(value):
        raise ValueError("JSON1 unavailable")
    database.create_function("json_valid", 1, unavailable)
    with pytest.raises(ValueError, match="JSON1"):
        initialize_skill_binding_schema(database)
    assert _catalog(database) == before and not database.in_transaction


@pytest.mark.parametrize("operation", ["initialize", "record", "preflight", "inspect"])
def test_binding_apis_reject_active_caller_transaction_without_owning_it(database, context, operation):
    card, step, _ = context
    database.execute("BEGIN")
    before = _facts(database)
    try:
        with pytest.raises(ValueError, match="transaction"):
            if operation == "initialize":
                initialize_skill_binding_schema(database)
            elif operation == "record":
                record_skill_invocation_binding(database, "run_bound", "call_1", step, card.ref)
            elif operation == "preflight":
                preflight_skill_binding(database, [step], card.ref)
            else:
                inspect_skill_trace(database, "run_bound")
        assert database.in_transaction and _facts(database) == before
    finally:
        database.rollback()


@pytest.mark.parametrize("operation", ["initialize", "record", "preflight"])
def test_binding_writes_require_foreign_keys_without_changing_pragma(database, context, operation):
    card, step, _ = context
    database.execute("PRAGMA foreign_keys=OFF")
    with pytest.raises(ValueError, match="foreign_keys"):
        if operation == "initialize":
            initialize_skill_binding_schema(database)
        elif operation == "record":
            record_skill_invocation_binding(database, "run_bound", "call_1", step, card.ref)
        else:
            preflight_skill_binding(database, [step], card.ref)
    assert database.execute("PRAGMA foreign_keys").fetchone()[0] == 0


def test_binding_is_exact_and_returned_only_after_commit(database, context):
    card, step, _ = context
    seen = []
    database.set_trace_callback(seen.append)
    result = record_skill_invocation_binding(database, "run_bound", "call_1", step, card.ref)
    database.set_trace_callback(None)
    assert not database.in_transaction
    assert result == dict(database.execute("SELECT * FROM skill_invocation_bindings").fetchone())
    assert result["card_sha256"] == hashlib.sha256(card.canonical_bytes()).hexdigest()
    assert result["arguments_sha256"] == hashlib.sha256(canonical_json_bytes(step.arguments)).hexdigest()
    begin = next(i for i, sql in enumerate(seen) if sql == "BEGIN IMMEDIATE")
    run_read = next(i for i, sql in enumerate(seen) if sql.startswith("SELECT status, ended_at"))
    insert = next(i for i, sql in enumerate(seen) if sql.startswith("INSERT INTO main.skill_invocation_bindings"))
    assert begin < run_read < insert < seen.index("COMMIT")
    result["skill_version"] = 999
    assert database.execute("SELECT skill_version FROM skill_invocation_bindings").fetchone()[0] == 1


@pytest.mark.parametrize("bad", [None, "", " ", 1, True, "x\x00y"])
@pytest.mark.parametrize("field", ["run_id", "tool_call_id"])
def test_binding_rejects_invalid_identity(database, context, bad, field):
    card, step, _ = context
    values = {"run_id": "run_bound", "tool_call_id": "call_1"}
    values[field] = bad
    with pytest.raises((ValueError, TypeError)):
        record_skill_invocation_binding(database, **values, step=step, skill_ref=card.ref)
    assert not list(database.execute("SELECT * FROM skill_invocation_bindings"))


@pytest.mark.parametrize("arguments", [{1: "x"}, {"a": (1,2)}, {"a": [{1: "x"}]}, {"a": float("nan")}, {"a": b"x"}])
def test_direct_binding_never_normalizes_non_json_native_arguments(database, context, arguments):
    card, _, _ = context
    with pytest.raises((ValueError, TypeError)):
        record_skill_invocation_binding(database, "run_bound", "call_1", PlanStep("s", "read_file", arguments), card.ref)
    assert not list(database.execute("SELECT * FROM skill_invocation_bindings"))


def test_direct_binding_snapshots_inputs_before_waiting_for_write_lock(database, context):
    card, _, _ = context
    arguments = {"items": [{"value": "original"}]}
    snapshot = canonical_json_bytes(arguments)
    step = PlanStep("s", "read_file", arguments)
    def mutate(sql):
        if sql == "BEGIN IMMEDIATE":
            arguments["items"][0]["value"] = "changed"
    database.set_trace_callback(mutate)
    try:
        binding = record_skill_invocation_binding(database, "run_bound", "call_1", step, card.ref)
    finally:
        database.set_trace_callback(None)
    assert binding["arguments_sha256"] == hashlib.sha256(snapshot).hexdigest()


@pytest.mark.parametrize("status", ["missing", "COMPLETED", "FAILED", "INTERRUPTED", "ended"])
def test_binding_rejects_missing_or_terminal_run(database, context, status):
    card, step, _ = context
    run_id = "missing" if status == "missing" else "run_bound"
    if status != "missing":
        database.execute("UPDATE runs SET status=?,ended_at='ended'", ("RUNNING" if status == "ended" else status,))
    before = _facts(database)
    with pytest.raises(ValueError, match="RUNNING"):
        record_skill_invocation_binding(database, run_id, "call_1", step, card.ref)
    assert _facts(database) == before


def test_binding_cannot_be_added_after_any_invocation_event(database, context):
    card, step, _ = context
    _event(database, step, "STEP_PLANNED")
    before = _facts(database)
    with pytest.raises(ValueError, match="precede"):
        record_skill_invocation_binding(database, "run_bound", "call_1", step, card.ref)
    assert _facts(database) == before


@pytest.mark.parametrize("failure", ["ABORT", "IGNORE", "COMMIT"])
def test_real_binding_failure_rolls_back_without_fake_success(database, context, failure):
    card, step, _ = context
    before = _facts(database)
    if failure == "COMMIT":
        database.set_authorizer(lambda action,a,b,c,d: sqlite3.SQLITE_DENY if action == sqlite3.SQLITE_TRANSACTION and a == "COMMIT" else sqlite3.SQLITE_OK)
    else:
        raise_sql = "RAISE(IGNORE)" if failure == "IGNORE" else "RAISE(ABORT, 'injected failure')"
        database.execute(f"CREATE TEMP TRIGGER reject_binding BEFORE INSERT ON skill_invocation_bindings BEGIN SELECT {raise_sql}; END")
    try:
        with pytest.raises(sqlite3.DatabaseError):
            record_skill_invocation_binding(database, "run_bound", "call_1", step, card.ref)
    finally:
        database.set_authorizer(None)
    assert not database.in_transaction and _facts(database) == before


def test_initializer_commit_failure_rolls_back_all_003_objects(database):
    initialize_skill_schema(database)
    before = _catalog(database)
    database.set_authorizer(lambda action,a,b,c,d: sqlite3.SQLITE_DENY if action == sqlite3.SQLITE_TRANSACTION and a == "COMMIT" else sqlite3.SQLITE_OK)
    try:
        with pytest.raises(sqlite3.DatabaseError):
            initialize_skill_binding_schema(database)
    finally:
        database.set_authorizer(None)
    assert _catalog(database) == before and not database.in_transaction


@pytest.mark.parametrize("recursive", [0,1])
@pytest.mark.parametrize("attack", ["UPDATE", "DELETE", "REPLACE_CALL", "REPLACE_STEP", "IGNORE_CALL"])
def test_committed_binding_rejects_sql_mutation_and_replacement(database, context, recursive, attack):
    card, step, _ = context
    binding = record_skill_invocation_binding(database, "run_bound", "call_1", step, card.ref)
    before = _facts(database)
    database.execute(f"PRAGMA recursive_triggers={recursive}")
    with pytest.raises(sqlite3.IntegrityError):
        if attack == "UPDATE":
            database.execute("UPDATE skill_invocation_bindings SET skill_version=2")
        elif attack == "DELETE":
            database.execute("DELETE FROM skill_invocation_bindings")
        else:
            values = dict(binding)
            if attack == "REPLACE_STEP":
                values["tool_call_id"] = "another_call"
            _raw(database, values, "INSERT OR IGNORE" if attack == "IGNORE_CALL" else "INSERT OR REPLACE")
    assert _facts(database) == before


def test_binding_call_and_step_uniqueness_is_scoped_to_run(database, context, task_spec):
    card, step, workspace = context
    record_skill_invocation_binding(database, "run_bound", "call_1", step, card.ref)
    with pytest.raises(sqlite3.IntegrityError):
        record_skill_invocation_binding(database, "run_bound", "call_2", step, card.ref)
    with pytest.raises(sqlite3.IntegrityError):
        record_skill_invocation_binding(database, "run_bound", "call_1", PlanStep("another_step",step.tool_name,step.arguments), card.ref)
    create_run(database, task_spec, workspace, "explicit_plan", run_id="second_run")
    record_skill_invocation_binding(database, "second_run", "call_1", step, card.ref)
    assert database.execute("SELECT COUNT(*) FROM skill_invocation_bindings").fetchone()[0] == 2


@pytest.mark.parametrize("changes", [
    {"run_id":"missing"}, {"skill_version":2}, {"card_sha256":"0"*64}, {"tool_name":"run_tests"},
    {"arguments_sha256":"A"*64}, {"arguments_sha256":"bad"}, {"bound_state":"SHADOW"}, {"skill_version":0},
    {"tool_call_id":""}, {"step_id":""}, {"tool_name":""}, {"bound_at":""},
])
def test_sql_authorization_and_column_backstops(database, context, changes):
    card, step, _ = context
    with pytest.raises(sqlite3.IntegrityError):
        _raw(database, _values(card,step,**changes))
    assert not list(database.execute("SELECT * FROM skill_invocation_bindings"))


@pytest.mark.parametrize("state", ["CANDIDATE","SHADOW"])
def test_sql_allowlist_and_latest_state_are_not_python_only(database, context, state):
    card, step, _ = context
    other = SkillManager(database).create_version("untrusted",name="x",description="",instructions="data",allowed_tools=["read_file"])
    if state == "SHADOW":
        SkillManager(database).promote(other.skill_id,1,"SHADOW")
    with pytest.raises(sqlite3.IntegrityError,match="TRUSTED"):
        _raw(database,_values(other,step))
    with pytest.raises(sqlite3.IntegrityError,match="allowlist"):
        _raw(database,_values(card,step,tool_name="READ_FILE"))


def test_partial_binding_prefixes_have_stable_json_trace_without_execution_claim(database, context):
    card, step, _ = context
    record_skill_invocation_binding(database,"run_bound","call_1",step,card.ref)
    for count in range(4):
        report = inspect_skill_trace(database,"run_bound")
        assert set(report)=={"schema_version","run_id","mode","consistent","issues","invocations"}
        assert report["mode"]=="SKILL_BOUND" and report["consistent"] and not report["issues"]
        item = report["invocations"][0]
        assert set(item)=={"step_id","tool_call_id","tool_name","stored_skill","verified_skill","arguments_sha256","bound_state","binding_persisted","step_planned_seq","tool_intent_seq","tool_result_seq"}
        assert item["verified_skill"]=={"skill_id":card.skill_id,"skill_version":1,"card_sha256":hashlib.sha256(card.canonical_bytes()).hexdigest()}
        assert [item[key] for key in ("step_planned_seq","tool_intent_seq","tool_result_seq")]==[i if count>=i else None for i in (1,2,3)]
        encoded=json.dumps(report,allow_nan=False)
        assert all(word not in encoded for word in ("CONFIRMED_EXECUTED","CONFIRMED_NOT_EXECUTED","SKILL_FAULT","retry"))
        if count<3:
            _event(database,step,("STEP_PLANNED","TOOL_INTENT","TOOL_RESULT")[count])


@pytest.mark.parametrize("kind,changes", [
    ("STEP_PLANNED",{"tool_name":"write_file"}), ("STEP_PLANNED",{"arguments":{"path":"wrong"}}),
    ("STEP_PLANNED",{"extra":"forbidden"}), ("TOOL_INTENT",{"tool_name":"write_file"}),
    ("TOOL_INTENT",{"arguments":{"path":"wrong"}}), ("TOOL_INTENT",{"mutating":"true"}),
    ("TOOL_RESULT",{"tool_name":"write_file"}), ("TOOL_RESULT",{"duration_ms":-1}),
])
def test_skill_trace_rejects_binding_event_disagreement(database,context,kind,changes):
    card,step,_=context
    record_skill_invocation_binding(database,"run_bound","call_1",step,card.ref)
    for event_kind in ("STEP_PLANNED","TOOL_INTENT","TOOL_RESULT"):
        _event(database,step,event_kind,**(changes if event_kind==kind else {}))
    report=inspect_skill_trace(database,"run_bound")
    assert not report["consistent"] and any(issue["code"]=="BINDING_EVENT_MISMATCH" for issue in report["issues"])


@pytest.mark.parametrize("kind",["STEP_PLANNED","TOOL_INTENT","TOOL_RESULT"])
def test_skill_trace_rejects_duplicate_invocation_events(database,context,kind):
    card,step,_=context
    record_skill_invocation_binding(database,"run_bound","call_1",step,card.ref)
    _event(database,step,kind)
    _event(database,step,kind)
    assert not inspect_skill_trace(database,"run_bound")["consistent"]


@pytest.mark.parametrize("order",[("TOOL_INTENT",),("TOOL_RESULT",),("TOOL_INTENT","STEP_PLANNED"),("STEP_PLANNED","TOOL_RESULT","TOOL_INTENT")])
def test_skill_trace_requires_planned_before_intent_before_result(database,context,order):
    card,step,_=context
    record_skill_invocation_binding(database,"run_bound","call_1",step,card.ref)
    for kind in order:
        _event(database,step,kind)
    assert not inspect_skill_trace(database,"run_bound")["consistent"]


@pytest.mark.parametrize("call",["wrong_call",None,""])
def test_skill_trace_reports_unbound_intent_without_misattributing_skill(database,context,call):
    card,step,_=context
    record_skill_invocation_binding(database,"run_bound","call_1",step,card.ref)
    _event(database,step,"TOOL_INTENT",call=call)
    report=inspect_skill_trace(database,"run_bound")
    assert not report["consistent"]
    assert any(issue["code"]=="UNBOUND_TOOL_INVOCATION" for issue in report["issues"])
    assert report["invocations"][0]["tool_intent_seq"] is None


def test_skill_trace_detects_wrong_call_id_on_planned_bound_step(database,context):
    card,step,_=context
    record_skill_invocation_binding(database,"run_bound","call_1",step,card.ref)
    _event(database,step,"STEP_PLANNED",call="wrong_call")
    assert not inspect_skill_trace(database,"run_bound")["consistent"]


@pytest.mark.parametrize("field,value",[("card_sha256","0"*64),("skill_version",999),("arguments_sha256","bad"),("bound_state","CANDIDATE")])
def test_trace_distinguishes_stored_from_unverified_reference(database,context,field,value):
    card,step,_=context
    record_skill_invocation_binding(database,"run_bound","call_1",step,card.ref)
    database.execute("DROP TRIGGER skill_bindings_no_update")
    database.execute("PRAGMA foreign_keys=OFF")
    database.execute("PRAGMA ignore_check_constraints=ON")
    database.execute(f"UPDATE skill_invocation_bindings SET {field}=?",(value,))
    database.execute("PRAGMA ignore_check_constraints=OFF")
    database.execute("PRAGMA foreign_keys=ON")
    before=_facts(database)
    report=inspect_skill_trace(database,"run_bound")
    assert not report["consistent"] and report["invocations"][0]["verified_skill"] is None
    assert report["invocations"][0]["stored_skill"]["skill_id"]==card.skill_id
    assert _facts(database)==before


def test_trace_is_query_only_and_does_not_change_facts_schema_settings_or_workspace(database,context):
    card,step,workspace=context
    (workspace/"untouched.txt").write_bytes(b'original\r\n')
    record_skill_invocation_binding(database,"run_bound","call_1",step,card.ref)
    before, schema, settings, factory = _facts(database),_catalog(database),_settings(database),database.row_factory
    files_before={path.name:(path.read_bytes(),path.stat().st_mtime_ns) for path in workspace.iterdir()}
    statements=[]
    database.execute("PRAGMA query_only=ON")
    database.set_trace_callback(statements.append)
    try:
        assert inspect_skill_trace(database,"run_bound")["consistent"]
    finally:
        database.set_trace_callback(None)
    assert _facts(database)==before and _catalog(database)==schema
    assert _settings(database)==settings and database.row_factory is factory and not database.in_transaction
    assert files_before=={path.name:(path.read_bytes(),path.stat().st_mtime_ns) for path in workspace.iterdir()}
    assert statements[0]=="BEGIN" and statements[-1]=="COMMIT"
    assert not any(sql.lstrip().upper().startswith(("INSERT","UPDATE","DELETE","CREATE","DROP","ALTER","PRAGMA")) for sql in statements)


def test_legacy_trace_needs_no_skill_schema(database,task_spec,tmp_path):
    create_run(database,task_spec,tmp_path,"explicit_plan",run_id="legacy")
    before=_catalog(database)
    report=inspect_skill_trace(database,"legacy")
    assert report=={"schema_version":1,"run_id":"legacy","mode":"LEGACY_UNBOUND","consistent":True,"issues":[],"invocations":[]}
    assert _catalog(database)==before


def test_trace_uses_one_committed_snapshot_across_concurrent_binding_and_events(database,context):
    card,step,_=context
    record_skill_invocation_binding(database,"run_bound","call_1",step,card.ref)
    path=database.execute("PRAGMA database_list").fetchone()[2]
    changed=[]
    def concurrent_write(sql):
        if sql.startswith("SELECT * FROM events WHERE run_id") and not changed:
            changed.append(True)
            other=connect_database(path)
            try:
                second=PlanStep("step_2",step.tool_name,step.arguments)
                record_skill_invocation_binding(other,"run_bound","call_2",second,card.ref)
                _event(other,second,"STEP_PLANNED",call="call_2")
                _event(other,second,"TOOL_INTENT",call="call_2")
            finally:
                other.close()
    database.set_trace_callback(concurrent_write)
    try:
        report=inspect_skill_trace(database,"run_bound")
    finally:
        database.set_trace_callback(None)
    assert changed and report["consistent"] and len(report["invocations"])==1
    fresh=inspect_skill_trace(database,"run_bound")
    assert fresh["consistent"] and len(fresh["invocations"])==2


def test_concurrent_binding_collision_has_one_committed_winner(database,context):
    card,step,_=context
    path=database.execute("PRAGMA database_list").fetchone()[2]
    barrier=Barrier(2)
    def write():
        connection=connect_database(path)
        try:
            barrier.wait(timeout=10)
            try:
                record_skill_invocation_binding(connection,"run_bound","call_1",step,card.ref)
                return "committed"
            except sqlite3.IntegrityError:
                assert not connection.in_transaction
                return "rejected"
        finally:
            connection.close()
    with ThreadPoolExecutor(max_workers=2) as pool:
        results=list(pool.map(lambda _:write(),range(2)))
    assert sorted(results)==["committed","rejected"]
    assert database.execute("SELECT COUNT(*) FROM skill_invocation_bindings").fetchone()[0]==1


@pytest.mark.parametrize("status,ended_at", [
    ("COMPLETED", "ended"), ("FAILED", "ended"), ("INTERRUPTED", "ended"), ("RUNNING", "ended"),
])
def test_direct_sql_binding_rejects_terminal_or_ended_run(database, context, status, ended_at):
    card, step, _ = context
    database.execute("UPDATE runs SET status=?,ended_at=?", (status, ended_at))
    before = _facts(database)
    with pytest.raises(sqlite3.IntegrityError, match="RUNNING"):
        _raw(database, _values(card, step))
    assert _facts(database) == before


@pytest.mark.parametrize("kind", ["STEP_PLANNED", "TOOL_INTENT", "TOOL_RESULT"])
def test_skill_trace_rejects_event_envelope_step_identity_mismatch(database, context, kind):
    card, step, _ = context
    record_skill_invocation_binding(database, "run_bound", "call_1", step, card.ref)
    for event_kind in ("STEP_PLANNED", "TOOL_INTENT", "TOOL_RESULT"):
        _event(database, step, event_kind)
    database.execute("UPDATE events SET step_id='wrong_step' WHERE event_type=?", (kind,))
    before = _facts(database)
    report = inspect_skill_trace(database, "run_bound")
    assert not report["consistent"]
    assert any(issue["code"] == "BINDING_EVENT_MISMATCH" for issue in report["issues"])
    assert _facts(database) == before


@pytest.mark.parametrize("corruption", ["hash", "history", "source", "missing"])
def test_reader_does_not_verify_or_repair_corrupt_registry_after_binding(database, context, corruption):
    card, step, _ = context
    binding = record_skill_invocation_binding(database, "run_bound", "call_1", step, card.ref)
    if corruption == "hash":
        database.execute("DROP TRIGGER skill_versions_no_update")
        database.execute("UPDATE skill_versions SET card_sha256=?", ("0" * 64,))
    elif corruption == "source":
        database.execute("DROP TRIGGER skill_versions_no_update")
        database.execute("UPDATE skill_versions SET source_kind='DERIVED',source_skill_id=skill_id,source_skill_version=1")
    elif corruption == "history":
        database.execute("DROP TRIGGER skill_state_events_no_delete")
        database.execute("DELETE FROM skill_state_events")
    else:
        database.execute("DROP TRIGGER skill_versions_no_delete")
        database.execute("PRAGMA foreign_keys=OFF")
        database.execute("DELETE FROM skill_versions")
        database.execute("PRAGMA foreign_keys=ON")
    before, schema = _facts(database), _catalog(database)
    database.execute("PRAGMA query_only=ON")
    report = inspect_skill_trace(database, "run_bound")
    assert not report["consistent"]
    assert report["invocations"][0]["verified_skill"] is None
    assert report["invocations"][0]["stored_skill"] == {
        name: binding[name] for name in ("skill_id", "skill_version", "card_sha256")
    }
    assert any(issue["code"] == "SKILL_BINDING_INTEGRITY" for issue in report["issues"])
    assert _facts(database) == before and _catalog(database) == schema


@pytest.mark.parametrize("name", [
    "runs", "events", "skills", "skill_versions", "skill_state_events", "skill_invocation_bindings",
])
@pytest.mark.parametrize("kind", ["table", "view"])
@pytest.mark.parametrize("casing", ["lower", "upper", "mixed"])
def test_binding_apis_reject_temporary_shadow_facts(database, context, name, kind, casing):
    card, step, _ = context
    alias = name if casing == "lower" else name.upper() if casing == "upper" else name.title()
    if kind == "table":
        database.execute(f"CREATE TEMP TABLE {alias} AS SELECT * FROM main.{name}")
    else:
        database.execute(f"CREATE TEMP VIEW {alias} AS SELECT * FROM main.{name}")
    main_before = {
        table: tuple(tuple(row) for row in database.execute(f"SELECT * FROM main.{table} ORDER BY 1,2"))
        for table in ("runs", "events", "skills", "skill_versions", "skill_state_events", "skill_invocation_bindings")
    }
    for operation in (
        lambda: initialize_skill_binding_schema(database),
        lambda: preflight_skill_binding(database, [step], card.ref),
        lambda: record_skill_invocation_binding(database, "run_bound", "call_1", step, card.ref),
        lambda: inspect_skill_trace(database, "run_bound"),
    ):
        with pytest.raises(ValueError, match="TEMP shadowing"):
            operation()
        assert not database.in_transaction
    assert main_before == {
        table: tuple(tuple(row) for row in database.execute(f"SELECT * FROM main.{table} ORDER BY 1,2"))
        for table in main_before
    }


def test_unrelated_temp_objects_preserve_durable_main_binding(database, context):
    card, step, _ = context
    database.execute("CREATE TEMP TABLE unrelated(value TEXT)")
    database.execute("INSERT INTO unrelated VALUES ('connection local')")
    binding = record_skill_invocation_binding(database, "run_bound", "call_1", step, card.ref)
    other = connect_database(database.execute("PRAGMA database_list").fetchone()[2])
    try:
        assert dict(other.execute("SELECT * FROM main.skill_invocation_bindings").fetchone()) == binding
        assert inspect_skill_trace(other, "run_bound")["consistent"]
    finally:
        other.close()
    assert database.execute("SELECT value FROM unrelated").fetchone()[0] == "connection local"


def test_real_deferred_foreign_key_commit_failure_rolls_back_binding(database, context):
    card, step, _ = context
    database.execute("CREATE TABLE commit_probe(run_id TEXT REFERENCES runs(run_id) DEFERRABLE INITIALLY DEFERRED, marker TEXT)")
    database.execute("""CREATE TEMP TRIGGER fail_binding_commit AFTER INSERT ON main.skill_invocation_bindings
        BEGIN INSERT INTO commit_probe VALUES ('missing_run', 'rollback'); END""")
    before = _facts(database)
    with pytest.raises(sqlite3.IntegrityError, match="FOREIGN KEY"):
        record_skill_invocation_binding(database, "run_bound", "call_1", step, card.ref)
    assert not database.in_transaction and _facts(database) == before


def test_skill_binding_import_does_not_open_database_or_perform_ddl():
    script = '''
import sqlite3, sys
sys.path.insert(0, sys.argv[1])
def forbidden(*args, **kwargs):
    raise AssertionError("module import opened a database")
sqlite3.connect = forbidden
import axis_evo.skill_binding
'''
    result = subprocess.run([sys.executable, "-c", script, str(Path(__file__).resolve().parents[2] / "src")],
                            capture_output=True, text=True, encoding="utf-8", timeout=10)
    assert result.returncode == 0, result.stdout + result.stderr
