"""Recovery facts use owned atomic writes and reject silent SQLite failures."""

from pathlib import Path
import sqlite3
import sys

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from axis_evo.agent_episode_storage import initialize_agent_episode_schema
from axis_evo.checkpoint_storage import initialize_checkpoint_schema
from axis_evo.planning_provenance import initialize_skill_planning_schema
from axis_evo.recovery_manager import (
    assess_and_record_recovery, assess_recovery, create_recovery_case, inspect_recovery_case,
    propose_recovery,
)
from axis_evo.recovery_storage import initialize_recovery_schema
from axis_evo.skill_binding import initialize_skill_binding_schema
from axis_evo.skill_storage import initialize_skill_schema
from axis_evo.storage import connect_database


TABLES = ("recovery_cases", "recovery_assessments", "recovery_proposals", "recovery_dispatches", "recovery_outcomes")


@pytest.mark.parametrize('table,target', [('recovery_dispatches','source'),('recovery_outcomes','source'),('recovery_outcomes','child')])
def test_publication_trigger_mutation_rolls_back_source_and_child_facts(recovery_source,table,target):
    from axis_evo.recovery_continuation import execute_approved_recovery
    info=recovery_source
    c=info['connection']
    case,assessment,proposal=proposal_for(info)
    run_id=info['source_run_id'] if target=='source' else proposal.data['reserved_child_run_id']
    source_before=[tuple(r) for r in c.execute('SELECT * FROM runs WHERE run_id=?',(info['source_run_id'],))]
    c.execute(f"CREATE TEMP TRIGGER damage_publication AFTER INSERT ON main.{table} BEGIN UPDATE runs SET model_plugin='damaged' WHERE run_id='{run_id}'; END")
    with pytest.raises(ValueError):
        execute_approved_recovery(c,case.case_id,proposal.proposal_id,proposal.recovery_sha256,info['registry'],boundary=info['boundary'])
    assert not c.in_transaction
    assert [tuple(r) for r in c.execute('SELECT * FROM runs WHERE run_id=?',(info['source_run_id'],))]==source_before
    assert c.execute('SELECT COUNT(*) FROM '+table).fetchone()[0]==0
    if table=='recovery_dispatches':
        assert c.execute('SELECT COUNT(*) FROM runs').fetchone()[0]==1
    else:
        assert c.execute('SELECT model_plugin FROM runs WHERE run_id=?',(proposal.data['reserved_child_run_id'],)).fetchone()[0]=='recovery_verified_suffix'


def initialize_previous(root):
    root.mkdir(parents=True, exist_ok=True)
    c = connect_database(root / "facts.sqlite3")
    for initialize in (initialize_skill_schema, initialize_skill_binding_schema,
                       initialize_skill_planning_schema, initialize_agent_episode_schema,
                       initialize_checkpoint_schema):
        initialize(c)
    return c


@pytest.fixture
def recovery_source(tmp_path):
    from recovery_harness import build_source, open_connection, registry, boundary
    info = build_source(tmp_path / "source")
    info = {**info, **{key: Path(info[key]) for key in ("root", "source_workspace", "task_path", "database")}}
    c = open_connection(info)
    initialize_recovery_schema(c)
    (info["root"] / "recovery-assets").mkdir()
    info = {**info, "connection": c, "registry": registry(), "boundary": boundary(info)}
    try:
        yield info
    finally:
        c.close()


def case_for(info):
    return create_recovery_case(info["connection"], info["source_run_id"], info["checkpoint_id"])


def proposal_for(info):
    c = info["connection"]
    case = case_for(info)
    assessment = assess_and_record_recovery(c, case.case_id, boundary=info["boundary"])
    proposal = propose_recovery(c, case.case_id, assessment.assessment_id, info["registry"],
                               info["root"] / "recovery-assets", boundary=info["boundary"])
    return case, assessment, proposal


def recovery_rows(c):
    return {name: [tuple(row) for row in c.execute("SELECT * FROM main." + name + " ORDER BY 1")]
            for name in TABLES}


def test_recovery_initializer_atomic_idempotent_and_preserves_pragmas(tmp_path):
    c = initialize_previous(tmp_path)
    try:
        pragmas = ("foreign_keys", "journal_mode", "synchronous", "busy_timeout", "recursive_triggers", "query_only")
        before = {name: c.execute("PRAGMA " + name).fetchone()[0] for name in pragmas}
        initialize_recovery_schema(c)
        schema = [tuple(row) for row in c.execute("SELECT * FROM main.sqlite_master ORDER BY name")]
        initialize_recovery_schema(c)
        assert schema == [tuple(row) for row in c.execute("SELECT * FROM main.sqlite_master ORDER BY name")]
        assert before == {name: c.execute("PRAGMA " + name).fetchone()[0] for name in pragmas}
        assert all(c.execute("SELECT 1 FROM main.sqlite_master WHERE type='table' AND name=?", (name,)).fetchone() for name in TABLES)
    finally:
        c.close()


@pytest.mark.parametrize("mode", ["missing_previous", "foreign_keys_off", "caller_transaction", "weak_table", "temp_table", "temp_view", "weak_previous"])
def test_recovery_initializer_rejects_bad_context_without_partial_schema(tmp_path, mode):
    c = initialize_previous(tmp_path)
    try:
        if mode == "missing_previous":
            c.execute("DROP TABLE checkpoint_artifacts")
        elif mode == "foreign_keys_off":
            c.execute("PRAGMA foreign_keys=OFF")
        elif mode == "caller_transaction":
            c.execute("BEGIN")
            c.execute("CREATE TABLE caller_marker(x)")
            c.execute("INSERT INTO caller_marker VALUES (7)")
        elif mode == "weak_table":
            c.execute("CREATE TABLE recovery_cases(x)")
        elif mode == "temp_table":
            c.execute("CREATE TEMP TABLE RECOVERY_CASES(x)")
        elif mode == "temp_view":
            c.execute("CREATE TEMP VIEW recovery_dispatches AS SELECT 1 AS x")
        else:
            c.execute("DROP TRIGGER checkpoint_records_no_update")
        with pytest.raises((ValueError, sqlite3.Error)):
            initialize_recovery_schema(c)
        if mode == "caller_transaction":
            assert c.in_transaction and c.execute("SELECT x FROM caller_marker").fetchone()[0] == 7
            c.rollback()
        assert not c.execute("SELECT 1 FROM main.sqlite_master WHERE name='recovery_assessments'").fetchone()
    finally:
        c.close()


def test_recovery_initializer_commit_failure_rolls_back_ddl(tmp_path):
    c = initialize_previous(tmp_path)
    created = False
    def deny(action, name, value, database, source):
        nonlocal created
        if action == sqlite3.SQLITE_CREATE_TABLE and name == "recovery_cases":
            created = True
        if created and action == sqlite3.SQLITE_TRANSACTION and name == "COMMIT":
            return sqlite3.SQLITE_DENY
        return sqlite3.SQLITE_OK
    try:
        c.set_authorizer(deny)
        with pytest.raises(sqlite3.Error):
            initialize_recovery_schema(c)
        c.set_authorizer(None)
        assert not c.in_transaction
        assert not c.execute("SELECT 1 FROM main.sqlite_master WHERE name LIKE 'recovery_%'").fetchone()
    finally:
        c.set_authorizer(None)
        c.close()


def inject_failure(c, table, failure):
    payload = ", 'test-only publication failure'" if failure == "ABORT" else ""
    c.execute("CREATE TEMP TRIGGER injected_failure BEFORE INSERT ON main." + table
              + " BEGIN SELECT RAISE(" + failure + payload + "); END")


@pytest.mark.parametrize("table", ["recovery_cases", "recovery_assessments", "recovery_proposals", "recovery_dispatches"])
@pytest.mark.parametrize("failure", ["ABORT", "IGNORE"])
def test_real_recovery_insert_failure_never_reports_success_or_executes(recovery_source, table, failure):
    from axis_evo.recovery_continuation import execute_approved_recovery
    info = recovery_source
    c = info["connection"]
    if table == "recovery_cases":
        operation = lambda: case_for(info)
    else:
        case = case_for(info)
        if table == "recovery_assessments":
            operation = lambda: assess_and_record_recovery(c, case.case_id, boundary=info["boundary"])
        else:
            assessment = assess_and_record_recovery(c, case.case_id, boundary=info["boundary"])
            if table == "recovery_proposals":
                operation = lambda: propose_recovery(c, case.case_id, assessment.assessment_id, info["registry"],
                    info["root"] / "recovery-assets", boundary=info["boundary"])
            else:
                proposal = propose_recovery(c, case.case_id, assessment.assessment_id, info["registry"],
                    info["root"] / "recovery-assets", boundary=info["boundary"])
                operation = lambda: execute_approved_recovery(c, case.case_id, proposal.proposal_id,
                    proposal.recovery_sha256, info["registry"], boundary=info["boundary"])
    before = recovery_rows(c)
    run_count = c.execute("SELECT COUNT(*) FROM main.runs").fetchone()[0]
    source_bytes = {p.relative_to(info["source_workspace"]).as_posix(): p.read_bytes()
                    for p in info["source_workspace"].rglob("*") if p.is_file()}
    inject_failure(c, table, failure)
    with pytest.raises((ValueError, sqlite3.Error)):
        operation()
    assert not c.in_transaction
    assert before == recovery_rows(c)
    assert run_count == c.execute("SELECT COUNT(*) FROM main.runs").fetchone()[0]
    assert source_bytes == {p.relative_to(info["source_workspace"]).as_posix(): p.read_bytes()
                           for p in info["source_workspace"].rglob("*") if p.is_file()}


@pytest.mark.parametrize("table", ["recovery_cases", "recovery_assessments", "recovery_proposals", "recovery_dispatches"])
def test_real_commit_failure_does_not_publish_recovery_fact(recovery_source, table):
    from axis_evo.recovery_continuation import execute_approved_recovery
    info = recovery_source
    c = info["connection"]
    if table == "recovery_cases":
        operation = lambda: case_for(info)
    else:
        case = case_for(info)
        if table == "recovery_assessments":
            operation = lambda: assess_and_record_recovery(c, case.case_id, boundary=info["boundary"])
        else:
            assessment = assess_and_record_recovery(c, case.case_id, boundary=info["boundary"])
            if table == "recovery_proposals":
                operation = lambda: propose_recovery(c, case.case_id, assessment.assessment_id,
                    info["registry"], info["root"] / "recovery-assets", boundary=info["boundary"])
            else:
                proposal = propose_recovery(c, case.case_id, assessment.assessment_id,
                    info["registry"], info["root"] / "recovery-assets", boundary=info["boundary"])
                operation = lambda: execute_approved_recovery(c, case.case_id, proposal.proposal_id,
                    proposal.recovery_sha256, info["registry"], boundary=info["boundary"])
    before = recovery_rows(c)
    inserted = False
    def deny(action, name, value, database, source):
        nonlocal inserted
        if action == sqlite3.SQLITE_INSERT and name == table:
            inserted = True
        if inserted and action == sqlite3.SQLITE_TRANSACTION and name == "COMMIT":
            return sqlite3.SQLITE_DENY
        return sqlite3.SQLITE_OK
    c.set_authorizer(deny)
    try:
        with pytest.raises(sqlite3.Error):
            operation()
    finally:
        c.set_authorizer(None)
    assert not c.in_transaction and before == recovery_rows(c)
    assert c.execute("SELECT COUNT(*) FROM main.runs").fetchone()[0] == 1


def test_recovery_apis_do_not_rollback_caller_owned_transactions(recovery_source):
    info = recovery_source
    c = info["connection"]
    case = case_for(info)
    c.execute("BEGIN")
    c.execute("CREATE TABLE caller_marker(x)")
    c.execute("INSERT INTO caller_marker VALUES (7)")
    operations = [lambda: initialize_recovery_schema(c), lambda: case_for(info),
                  lambda: assess_recovery(c, case.case_id, boundary=info["boundary"]),
                  lambda: assess_and_record_recovery(c, case.case_id, boundary=info["boundary"]),
                  lambda: inspect_recovery_case(c, case.case_id)]
    for operation in operations:
        with pytest.raises(ValueError):
            operation()
        assert c.in_transaction and c.execute("SELECT x FROM caller_marker").fetchone()[0] == 7
    c.rollback()


@pytest.mark.parametrize("table", TABLES)
@pytest.mark.parametrize("operation", ["UPDATE", "DELETE", "REPLACE", "DUPLICATE"])
def test_all_committed_recovery_tables_reject_rewriting(recovery_source, table, operation):
    from axis_evo.recovery_continuation import execute_approved_recovery
    info = recovery_source
    c = info["connection"]
    case, assessment, proposal = proposal_for(info)
    run = execute_approved_recovery(c, case.case_id, proposal.proposal_id, proposal.recovery_sha256,
                                   info["registry"], boundary=info["boundary"])
    assert run.status == "COMPLETED"
    before = recovery_rows(c)
    assert before[table], "immutability must be tested on actual committed rows"
    first_column = c.execute("PRAGMA main.table_info(" + table + ")").fetchone()[1]
    with pytest.raises(sqlite3.IntegrityError):
        if operation == "UPDATE":
            c.execute("UPDATE main." + table + " SET " + first_column + "=" + first_column)
        elif operation == "DELETE":
            c.execute("DELETE FROM main." + table)
        else:
            c.execute("INSERT " + ("OR REPLACE " if operation == "REPLACE" else "")
                      + "INTO main." + table + " SELECT * FROM main." + table)
    assert before == recovery_rows(c)
