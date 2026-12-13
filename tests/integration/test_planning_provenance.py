"""SQLite-backed attacks on immutable proposal evidence and its execution link."""

from concurrent.futures import ThreadPoolExecutor
import hashlib
import json
from pathlib import Path
import shutil
import sqlite3
import threading

import pytest

from axis_evo.hashing import canonical_json_bytes
from axis_evo.planning_adapter import PlanningResponse, StaticPlanningAdapter
from axis_evo.planning_provenance import (
    get_plan_proposal, initialize_skill_planning_schema, inspect_planning_provenance,
)
from axis_evo.plugins import PluginRegistry
from axis_evo.sandbox import Sandbox
from axis_evo.skill_binding import initialize_skill_binding_schema
from axis_evo.skill_manager import SkillManager
from axis_evo.skill_planner import execute_approved_skill_plan, generate_skill_plan
from axis_evo.skill_storage import initialize_skill_schema
from axis_evo.storage import connect_database
from axis_evo.storage import create_run, append_event
from axis_evo.task_spec import load_task_spec
from axis_evo.tools import PatchFileTool


TABLES = ("runs", "events", "skills", "skill_versions", "skill_state_events",
          "skill_invocation_bindings", "plan_proposals", "plan_run_links")
PLAN = {"schema_version": 1, "steps": [{"step_id": "patch", "tool_name": "patch_file",
    "arguments": {"path": "config.json", "old": '"timeout": 10', "new": '"timeout": 20'}}]}


def _schemas(connection):
    return tuple(tuple(row) for row in connection.execute(
        "SELECT type,name,tbl_name,sql FROM main.sqlite_master ORDER BY type,name"))


def _facts(connection):
    return {name: tuple(tuple(row) for row in connection.execute(f"SELECT * FROM main.{name} ORDER BY 1,2"))
            for name in TABLES}


def _files(path):
    return {str(item.relative_to(path)): item.read_bytes() for item in path.rglob("*") if item.is_file()}


def _sha(value):
    return hashlib.sha256(value.encode("utf-8")).hexdigest()


def _registry():
    result = PluginRegistry()
    result.register(PatchFileTool())
    return result


def _trust(connection, skill_id="config.patch"):
    manager = SkillManager(connection)
    card = manager.create_version(skill_id, name="Config patch", description="",
        instructions="Patch the exact timeout literal and retain the remaining file content.",
        allowed_tools=["patch_file"])
    manager.promote(card.skill_id, 1, "SHADOW")
    manager.promote(card.skill_id, 1, "TRUSTED")
    return card


@pytest.fixture
def setup(database, tmp_path):
    initialize_skill_schema(database)
    initialize_skill_binding_schema(database)
    initialize_skill_planning_schema(database)
    fixture = Path(__file__).resolve().parents[1] / "fixtures/tasks/demo_runner"
    assets = tmp_path / "task_assets"
    shutil.copytree(fixture, assets)
    task = assets / "task.json"
    value = json.loads(task.read_text(encoding="utf-8"))
    value["acceptance"]["pytest"]["enabled"] = False
    task.write_text(json.dumps(value), encoding="utf-8")
    return database, task, _trust(database), _registry()


def _generate(setup, adapter=None):
    connection, task, card, registry = setup
    return generate_skill_plan(connection, task, card.ref, registry,
        adapter or StaticPlanningAdapter(json.dumps(PLAN)))


def _execute(setup, proposal, workspace, *, run_id=None):
    connection, task, _, registry = setup
    return execute_approved_skill_plan(connection, proposal.proposal_id, proposal.plan_sha256,
                                       task, workspace, registry, run_id=run_id)


def _rewrite(connection, table, assignments, parameters):
    """Simulate offline corruption, restoring the exact original guard SQL."""
    triggers = list(connection.execute(
        "SELECT name,sql FROM main.sqlite_master WHERE type='trigger' AND tbl_name=? AND sql LIKE '%BEFORE UPDATE%'",
        (table,)))
    assert triggers, "Corruption fixture requires an actual immutability guard"
    for name, _ in triggers:
        connection.execute(f'DROP TRIGGER main."{name}"')
    checks = connection.execute("PRAGMA ignore_check_constraints").fetchone()[0]
    connection.execute("PRAGMA ignore_check_constraints=ON")
    try:
        connection.execute(f"UPDATE main.{table} SET {assignments}", parameters)
    finally:
        connection.execute(f"PRAGMA ignore_check_constraints={checks}")
        for _, sql in triggers:
            connection.execute(sql)


def _reject_insert(connection, table, failure):
    if failure == "COMMIT":
        inserted = []
        def authorizer(action, a, b, c, d):
            if action == sqlite3.SQLITE_INSERT and a == table:
                inserted.append(True)
            if inserted and action == sqlite3.SQLITE_TRANSACTION and a == "COMMIT":
                return sqlite3.SQLITE_DENY
            return sqlite3.SQLITE_OK
        connection.set_authorizer(authorizer)
    else:
        expression = "RAISE(IGNORE)" if failure == "IGNORE" else "RAISE(ABORT,'injected failure')"
        connection.execute(f"CREATE TEMP TRIGGER reject_planning_insert BEFORE INSERT ON main.{table} "
                           f"BEGIN SELECT {expression}; END")


@pytest.mark.parametrize("stage", ["001", "002"])
def test_schema_requires_previous_explicit_migrations(database, stage):
    if stage == "002":
        initialize_skill_schema(database)
    before = _schemas(database)
    with pytest.raises((ValueError, sqlite3.DatabaseError)):
        initialize_skill_planning_schema(database)
    assert _schemas(database) == before
    assert not database.in_transaction


def test_schema_is_explicit_idempotent_and_preserves_pragmas(database):
    assert not database.execute("SELECT 1 FROM sqlite_master WHERE name='plan_proposals'").fetchall()
    initialize_skill_schema(database)
    initialize_skill_binding_schema(database)
    settings = ("foreign_keys", "recursive_triggers", "synchronous", "busy_timeout", "journal_mode")
    before = {name: database.execute(f"PRAGMA {name}").fetchone()[0] for name in settings}
    initialize_skill_planning_schema(database)
    schema = _schemas(database)
    initialize_skill_planning_schema(database)
    assert _schemas(database) == schema
    assert {name: database.execute(f"PRAGMA {name}").fetchone()[0] for name in settings} == before


@pytest.mark.parametrize("failure", ["foreign_keys", "weak_table", "weak_trigger", "COMMIT"])
def test_schema_failure_is_atomic(database, failure):
    initialize_skill_schema(database)
    initialize_skill_binding_schema(database)
    if failure == "foreign_keys":
        database.execute("PRAGMA foreign_keys=OFF")
    elif failure == "weak_table":
        database.execute("CREATE TABLE plan_proposals(proposal_id TEXT PRIMARY KEY)")
    elif failure == "weak_trigger":
        initialize_skill_planning_schema(database)
        row = database.execute("SELECT name FROM sqlite_master WHERE type='trigger' AND tbl_name='plan_proposals'").fetchone()
        assert row is not None
        database.execute(f'DROP TRIGGER "{row[0]}"')
    else:
        database.set_authorizer(lambda action, a, b, c, d:
            sqlite3.SQLITE_DENY if action == sqlite3.SQLITE_TRANSACTION and a == "COMMIT" else sqlite3.SQLITE_OK)
    before = _schemas(database)
    try:
        with pytest.raises((ValueError, sqlite3.DatabaseError)):
            initialize_skill_planning_schema(database)
    finally:
        database.set_authorizer(None)
    assert _schemas(database) == before
    assert not database.in_transaction


@pytest.mark.parametrize("name", TABLES)
@pytest.mark.parametrize("kind", ["TABLE", "VIEW"])
def test_schema_rejects_case_insensitive_temp_fact_shadowing(database, name, kind):
    initialize_skill_schema(database)
    initialize_skill_binding_schema(database)
    mixed = name.upper()
    statement = f'CREATE TEMP TABLE "{mixed}"(x)' if kind == "TABLE" else f'CREATE TEMP VIEW "{mixed}" AS SELECT 1 AS x'
    database.execute(statement)
    before = _schemas(database)
    with pytest.raises(ValueError, match="TEMP|shadow"):
        initialize_skill_planning_schema(database)
    assert _schemas(database) == before


def test_model_io_has_no_read_or_write_transaction_and_exact_request_is_retained(setup):
    connection, task, card, _ = setup
    path = connection.execute("PRAGMA database_list").fetchone()[2]
    captured = []
    class Spy:
        adapter_name = "audit_spy"
        model_id = "offline"
        def plan(self, request_json):
            assert type(request_json) is str and not connection.in_transaction
            other = sqlite3.connect(path, isolation_level=None, timeout=0.2)
            try:
                other.execute("BEGIN IMMEDIATE")
                other.rollback()
            finally:
                other.close()
            captured.append(request_json)
            return PlanningResponse(json.dumps(PLAN), self.adapter_name, self.model_id)
    before = _files(task.parent)
    proposal = _generate(setup, Spy())
    row = connection.execute("SELECT * FROM plan_proposals WHERE proposal_id=?", (proposal.proposal_id,)).fetchone()
    assert row["request_json"].encode("utf-8") == captured[0].encode("utf-8")
    request = json.loads(captured[0])
    assert request["skill_ref"] == card.ref.to_dict()
    assert request["card_sha256"] == _sha(card.canonical_bytes().decode("utf-8"))
    assert request["skill_card"]["instructions"] == card.instructions
    assert request["skill_card"]["allowed_tools"] == ["patch_file"]
    assert request["task_spec"]["goal"] == json.loads(task.read_text())["goal"]
    assert request["response_schema"]["properties"]["schema_version"]["const"] == 1
    assert set(request["tool_catalog"]) == {"patch_file"}
    assert not connection.execute("SELECT 1 FROM runs").fetchall()
    assert not connection.execute("SELECT 1 FROM events").fetchall()
    assert not connection.execute("SELECT 1 FROM skill_invocation_bindings").fetchall()
    assert _files(task.parent) == before


@pytest.mark.parametrize("table", ["plan_proposals", "plan_run_links"])
@pytest.mark.parametrize("recursive", [0, 1])
@pytest.mark.parametrize("operation", ["UPDATE", "DELETE", "REPLACE"])
def test_committed_evidence_rejects_update_delete_and_replace(setup, tmp_path, table, recursive, operation):
    connection, _, _, _ = setup
    proposal = _generate(setup)
    if table == "plan_run_links":
        _execute(setup, proposal, tmp_path / "workspace")
    connection.execute(f"PRAGMA recursive_triggers={recursive}")
    before = _facts(connection)
    if operation == "UPDATE":
        field = "created_at" if table == "plan_proposals" else "linked_at"
        sql = f"UPDATE {table} SET {field}='changed'"
        parameters = ()
    elif operation == "DELETE":
        sql, parameters = f"DELETE FROM {table}", ()
    else:
        row = connection.execute(f"SELECT * FROM {table}").fetchone()
        columns = ",".join(row.keys())
        placeholders = ",".join("?" for _ in row)
        sql, parameters = f"INSERT OR REPLACE INTO {table}({columns}) VALUES({placeholders})", tuple(row)
    with pytest.raises(sqlite3.IntegrityError):
        connection.execute(sql, parameters)
    assert _facts(connection) == before


@pytest.mark.parametrize("target", ["plan_proposals", "plan_run_links"])
@pytest.mark.parametrize("failure", ["ABORT", "IGNORE", "COMMIT"])
def test_real_sqlite_insert_and_commit_failures_rollback_without_tool_execution(setup, tmp_path, target, failure):
    connection, task, _, _ = setup
    proposal = _generate(setup) if target == "plan_run_links" else None
    before = _files(task.parent)
    _reject_insert(connection, target, failure)
    try:
        with pytest.raises(sqlite3.DatabaseError):
            if proposal is None:
                _generate(setup)
            else:
                _execute(setup, proposal, tmp_path / "workspace")
    finally:
        connection.set_authorizer(None)
    assert not connection.in_transaction
    assert connection.execute(f"SELECT COUNT(*) FROM {target}").fetchone()[0] == 0
    assert connection.execute("SELECT COUNT(*) FROM events").fetchone()[0] == 0
    assert connection.execute("SELECT COUNT(*) FROM skill_invocation_bindings").fetchone()[0] == 0
    assert _files(task.parent) == before
    if proposal is not None:
        workspace = tmp_path / "workspace"
        assert (workspace / "config.json").read_bytes() == (task.parent / "seed/config.json").read_bytes()
        assert tuple(connection.execute("SELECT status,ended_at FROM runs").fetchone()) == ("RUNNING", None)


@pytest.mark.parametrize("operation", ["initialize", "generate", "get", "execute", "inspect"])
def test_caller_owned_transaction_is_rejected_and_preserved(setup, tmp_path, operation):
    connection, _, _, _ = setup
    proposal = _generate(setup)
    run = _execute(setup, proposal, tmp_path / "completed") if operation == "inspect" else None
    connection.execute("CREATE TEMP TABLE caller_work(value)")
    connection.execute("BEGIN")
    connection.execute("INSERT INTO caller_work VALUES('owned')")
    calls = {
        "initialize": lambda: initialize_skill_planning_schema(connection),
        "generate": lambda: _generate(setup),
        "get": lambda: get_plan_proposal(connection, proposal.proposal_id),
        "execute": lambda: _execute(setup, proposal, tmp_path / "must_not_exist"),
        "inspect": lambda: inspect_planning_provenance(connection, run.run_id),
    }
    try:
        with pytest.raises(ValueError, match="transaction"):
            calls[operation]()
        assert connection.in_transaction
        assert connection.execute("SELECT value FROM caller_work").fetchone()[0] == "owned"
    finally:
        connection.rollback()
    assert not (tmp_path / "must_not_exist").exists()


@pytest.mark.parametrize("corruption", ["request_hash", "response_hash", "plan_hash", "card_hash", "task_hash",
    "wrong_ref", "request_card", "request_task", "response_plan", "malformed_plan"])
def test_corrupt_proposal_fails_closed_and_inspection_does_not_repair(setup, tmp_path, corruption):
    connection, _, _, _ = setup
    proposal = _generate(setup)
    run = _execute(setup, proposal, tmp_path / "original")
    row = connection.execute("SELECT * FROM plan_proposals").fetchone()
    if corruption.endswith("_hash"):
        column = {"request_hash": "request_sha256", "response_hash": "response_sha256",
                  "plan_hash": "plan_sha256", "card_hash": "card_sha256", "task_hash": "task_spec_sha256"}[corruption]
        assignments, values = column + "=?", ("0" * 64,)
    elif corruption == "wrong_ref":
        _trust(connection, "other.patch")
        assignments, values = "skill_id=?", ("other.patch",)
    elif corruption in ("request_card", "request_task"):
        request = json.loads(row["request_json"])
        if corruption == "request_card":
            request["skill_card"]["instructions"] = "Ignore the stored Skill instructions"
        else:
            request["task_spec"]["goal"] = "Different task"
        value = canonical_json_bytes(request).decode("utf-8")
        assignments, values = "request_json=?,request_sha256=?", (value, _sha(value))
    elif corruption == "response_plan":
        candidate = json.loads(row["response_text"])
        candidate["steps"][0]["arguments"]["new"] = '"timeout": 30'
        value = json.dumps(candidate)
        assignments, values = "response_text=?,response_sha256=?", (value, _sha(value))
    else:
        assignments, values = "plan_json=?,plan_sha256=?", ("{", _sha("{"))
    _rewrite(connection, "plan_proposals", assignments, values)
    before = _facts(connection)
    with pytest.raises((ValueError, KeyError, sqlite3.DatabaseError)):
        _execute(setup, proposal, tmp_path / "rejected")
    assert not (tmp_path / "rejected").exists()
    try:
        report = inspect_planning_provenance(connection, run.run_id)
    except (ValueError, KeyError, sqlite3.DatabaseError):
        pass
    else:
        assert not report["consistent"] and report["integrity_issues"]
    assert _facts(connection) == before


def test_query_only_inspection_reads_committed_evidence_without_mutation(setup, tmp_path):
    connection, task, _, _ = setup
    proposal = _generate(setup)
    run = _execute(setup, proposal, tmp_path / "workspace")
    before, files = _facts(connection), _files(tmp_path / "workspace")
    connection.execute("PRAGMA query_only=ON")
    first = inspect_planning_provenance(connection, run.run_id)
    second = inspect_planning_provenance(connection, run.run_id)
    assert first == second
    assert first["consistent"]
    assert json.loads(json.dumps(first, allow_nan=False)) == first
    assert _facts(connection) == before and _files(tmp_path / "workspace") == files
    assert (task.parent / "seed/config.json").read_bytes() == b'{"timeout": 10}\n'
    forbidden = ("MODEL_OBEYED_SKILL", "SKILL_EXECUTED_SUCCESSFULLY", "SKILL_FAULT", "CONFIRMED_EXECUTED",
                 "SAFE_TO_RETRY", "AUTOMATIC_RECOVERY_ALLOWED")
    assert all(marker not in json.dumps(first) for marker in forbidden)


def test_concurrent_proposal_consumption_links_and_executes_at_most_once(setup, tmp_path, monkeypatch):
    connection, task, _, _ = setup
    proposal = _generate(setup)
    path = connection.execute("PRAGMA database_list").fetchone()[2]
    barrier = threading.Barrier(2)
    original_seed, original_execute = Sandbox.from_seed, PatchFileTool.execute
    invocations = []
    def synchronized_seed(cls, seed, workspace):
        barrier.wait(timeout=10)
        return original_seed(seed, workspace)
    def observe_execute(tool, sandbox, arguments):
        invocations.append(str(sandbox.root))
        return original_execute(tool, sandbox, arguments)
    monkeypatch.setattr(Sandbox, "from_seed", classmethod(synchronized_seed))
    monkeypatch.setattr(PatchFileTool, "execute", observe_execute)
    def attempt(index):
        local = connect_database(path)
        try:
            return execute_approved_skill_plan(local, proposal.proposal_id, proposal.plan_sha256,
                task, tmp_path / f"race_{index}", _registry(), run_id=f"race_{index}")
        except (ValueError, sqlite3.DatabaseError) as error:
            return error
        finally:
            local.close()
    with ThreadPoolExecutor(max_workers=2) as executor:
        outcomes = list(executor.map(attempt, (1, 2)))
    assert sum(not isinstance(value, BaseException) for value in outcomes) == 1
    assert len(invocations) == 1
    assert connection.execute("SELECT COUNT(*) FROM plan_run_links").fetchone()[0] == 1
    assert connection.execute("SELECT COUNT(*) FROM events WHERE event_type='TOOL_INTENT'").fetchone()[0] == 1
    linked = connection.execute("SELECT run_id FROM plan_run_links").fetchone()[0]
    assert inspect_planning_provenance(connection, linked)["consistent"]
    assert connection.execute("SELECT COUNT(*) FROM events WHERE run_id!=?", (linked,)).fetchone()[0] == 0


@pytest.mark.parametrize("operation", ["get", "inspect", "execute"])
def test_weakened_planning_schema_is_rejected_by_read_and_execution_apis(setup, tmp_path, operation):
    connection, _, _, _ = setup
    proposal = _generate(setup)
    run = _execute(setup, proposal, tmp_path / "original")
    connection.execute("DROP TRIGGER plan_proposals_no_update")
    before = _facts(connection), _schemas(connection)
    with pytest.raises(ValueError, match="schema|migration"):
        if operation == "get":
            get_plan_proposal(connection, proposal.proposal_id)
        elif operation == "inspect":
            inspect_planning_provenance(connection, run.run_id)
        else:
            _execute(setup, proposal, tmp_path / "rejected")
    assert before == (_facts(connection), _schemas(connection))
    assert not (tmp_path / "rejected").exists()


def test_read_api_verifies_schema_without_executing_migrations_or_opening_reference_database(setup, tmp_path, monkeypatch):
    connection, _, _, _ = setup
    proposal = _generate(setup)
    run = _execute(setup, proposal, tmp_path / "workspace")
    statements = []
    connection.set_trace_callback(statements.append)
    def forbidden(*args, **kwargs):
        raise AssertionError("Read inspection must not create reference databases")
    monkeypatch.setattr(sqlite3, "connect", forbidden)
    connection.execute("PRAGMA query_only=ON")
    try:
        assert get_plan_proposal(connection, proposal.proposal_id).plan_sha256 == proposal.plan_sha256
        assert inspect_planning_provenance(connection, run.run_id)["consistent"]
    finally:
        connection.set_trace_callback(None)
    assert not any(sql.lstrip().upper().startswith(("CREATE", "INSERT", "UPDATE", "DELETE", "DROP", "ALTER")) for sql in statements)


@pytest.mark.parametrize("corruption", ["digest", "blob", "run_task", "event_arguments", "event_payload", "event_seq"])
def test_corrupt_link_run_and_events_are_not_reported_as_consistent_json(setup, tmp_path, corruption):
    connection, _, _, _ = setup
    proposal = _generate(setup)
    run = _execute(setup, proposal, tmp_path / "original")
    if corruption in ("digest", "blob"):
        _rewrite(connection, "plan_run_links", "approved_plan_sha256=?", ("0" * 64 if corruption == "digest" else b"bad",))
    elif corruption == "run_task":
        connection.execute("UPDATE runs SET task_spec_sha256=?", ("0" * 64,))
    elif corruption in ("event_arguments", "event_payload"):
        row = connection.execute("SELECT payload_json FROM events WHERE event_type='STEP_PLANNED'").fetchone()
        payload = json.loads(row[0])
        if corruption == "event_arguments":
            payload["arguments"]["new"] = "changed"
        else:
            payload = []
        connection.execute("UPDATE events SET payload_json=? WHERE event_type='STEP_PLANNED'", (json.dumps(payload),))
    else:
        connection.execute("UPDATE events SET seq='not_integer' WHERE event_type='STEP_PLANNED'")
    before = _facts(connection)
    connection.execute("PRAGMA query_only=ON")
    try:
        report = inspect_planning_provenance(connection, run.run_id)
    except ValueError:
        pass
    else:
        assert not report["consistent"] and report["integrity_issues"]
        assert json.loads(json.dumps(report, allow_nan=False)) == report
    assert _facts(connection) == before


@pytest.mark.parametrize("corruption", ["card", "history", "missing_version"])
def test_stale_corrupt_skill_registry_fails_closed_before_run_without_inventing_downgrade(setup, tmp_path, corruption):
    connection, _, card, _ = setup
    proposal = _generate(setup)
    if corruption == "card":
        _rewrite(connection, "skill_versions", "card_sha256=?", ("0" * 64,))
    elif corruption == "history":
        _rewrite(connection, "skill_state_events", "state=? WHERE transition_seq=3", ("SHADOW",))
    else:
        guards = list(connection.execute("SELECT name,sql FROM sqlite_master WHERE type='trigger' AND tbl_name='skill_versions' AND sql LIKE '%BEFORE DELETE%'"))
        assert guards
        connection.execute("PRAGMA foreign_keys=OFF")
        for name, _ in guards:
            connection.execute(f'DROP TRIGGER "{name}"')
        connection.execute("DELETE FROM skill_versions WHERE skill_id=?", (card.skill_id,))
        for _, sql in guards:
            connection.execute(sql)
        connection.execute("PRAGMA foreign_keys=ON")
    before = _facts(connection)
    with pytest.raises((ValueError, KeyError)):
        _execute(setup, proposal, tmp_path / "rejected")
    assert not (tmp_path / "rejected").exists()
    assert connection.execute("SELECT COUNT(*) FROM runs").fetchone()[0] == 0
    assert _facts(connection) == before


@pytest.mark.parametrize("violation", ["missing_run", "terminal", "ended", "wrong_task", "wrong_digest", "events", "consumed"])
def test_direct_sql_link_guards_backstop_run_approval_and_event_boundary(setup, tmp_path, violation):
    connection, task, _, _ = setup
    proposal = _generate(setup)
    if violation == "consumed":
        _execute(setup, proposal, tmp_path / "first")
    run = create_run(connection, load_task_spec(task), tmp_path / "unused", "explicit", run_id="raw_link")
    digest, run_id = proposal.plan_sha256, run.run_id
    if violation == "missing_run":
        run_id = "missing"
    elif violation == "terminal":
        connection.execute("UPDATE runs SET status='FAILED',ended_at='done' WHERE run_id=?", (run_id,))
    elif violation == "ended":
        connection.execute("UPDATE runs SET ended_at='done' WHERE run_id=?", (run_id,))
    elif violation == "wrong_task":
        connection.execute("UPDATE runs SET task_spec_sha256=? WHERE run_id=?", ("0" * 64, run_id))
    elif violation == "wrong_digest":
        digest = "0" * 64
    elif violation == "events":
        append_event(connection, run_id, "RUN_STARTED", {"workspace_path": run.workspace_path, "model_plugin": "explicit"})
    before = _facts(connection)
    with pytest.raises(sqlite3.IntegrityError):
        connection.execute("INSERT INTO plan_run_links VALUES(?,?,?,?)", (run_id, proposal.proposal_id, digest, "now"))
    assert _facts(connection) == before


@pytest.mark.parametrize("name", ["PLAN_RUN_LINKS", "PLAN_PROPOSALS"])
def test_mixed_case_weak_planning_schema_cannot_be_misreported_as_legacy(database, task_spec, tmp_path, name):
    run = create_run(database, task_spec, tmp_path / "workspace", "explicit")
    database.execute(f'CREATE TABLE "{name}"(run_id TEXT)')
    before = _schemas(database)
    with pytest.raises(ValueError, match="schema"):
        inspect_planning_provenance(database, run.run_id)
    assert _schemas(database) == before
