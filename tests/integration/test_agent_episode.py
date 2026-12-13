"""Real SQLite attacks on bounded attempts, immutable dispatch and fresh inputs."""

from concurrent.futures import ThreadPoolExecutor
import hashlib
import json
from pathlib import Path
import sqlite3
import threading

import pytest

from axis_evo.agent_episode_storage import initialize_agent_episode_schema
from axis_evo.agent_loop import (
    create_agent_episode, execute_approved_attempt, inspect_agent_episode,
    propose_next_attempt,
)
from axis_evo.hashing import canonical_json_bytes
from axis_evo.planning_adapter import PlanningResponse, StaticPlanningAdapter
from axis_evo.planning_provenance import (
    get_plan_proposal, initialize_skill_planning_schema,
)
from axis_evo.plugins import PluginRegistry
from axis_evo.skill_binding import initialize_skill_binding_schema
from axis_evo.skill_manager import SkillManager
from axis_evo.skill_planner import execute_approved_skill_plan, generate_skill_plan
from axis_evo.skill_storage import initialize_skill_schema
from axis_evo.storage import connect_database
from axis_evo.tools import PatchFileTool


NEW_TABLES = ("agent_episodes", "agent_attempts", "agent_attempt_facts", "agent_dispatches")
ALL_TABLES = ("runs", "events", "skills", "skill_versions", "skill_state_events",
              "skill_invocation_bindings", "plan_proposals", "plan_run_links") + NEW_TABLES


def _plan(value=20, *, old=10, step_id="patch"):
    return {"schema_version": 1, "steps": [{"step_id": step_id, "tool_name": "patch_file",
        "arguments": {"path": "config.json", "old": f'"timeout": {old}',
                      "new": f'"timeout": {value}'}}]}


def _registry():
    registry = PluginRegistry()
    registry.register(PatchFileTool())
    return registry


def _schemas(connection):
    return tuple(tuple(row) for row in connection.execute(
        "SELECT type,name,tbl_name,sql FROM main.sqlite_master ORDER BY type,name"))


def _facts(connection):
    return {name: tuple(tuple(row) for row in connection.execute(f"SELECT * FROM main.{name} ORDER BY 1,2"))
            for name in ALL_TABLES}


def _files(path):
    return {item.relative_to(path).as_posix(): item.read_bytes()
            for item in Path(path).rglob("*") if item.is_file()}


def _episode_directory(root, episode_id):
    return root / ("episode_" + hashlib.sha256(canonical_json_bytes(episode_id)).hexdigest()[:32])


@pytest.fixture
def setup(database, tmp_path):
    initialize_skill_schema(database)
    initialize_skill_binding_schema(database)
    initialize_skill_planning_schema(database)
    initialize_agent_episode_schema(database)
    assets = tmp_path / "assets"
    seed = assets / "seed"
    seed.mkdir(parents=True)
    (seed / "empty_directory").mkdir()
    (seed / "config.json").write_bytes(b'{"timeout": 10}\r\n')
    task = assets / "task.json"
    task.write_text(json.dumps({"schema_version": 1, "task_id": "agent_integration",
        "title": "Change timeout", "goal": "Change timeout from 10 to 20",
        "workspace": {"seed_dir": "seed"}, "acceptance": {
            "pytest": {"enabled": False, "args": []}, "file_assertions": [
                {"path": "config.json", "operator": "contains", "expected": '"timeout": 20'}]}}),
        encoding="utf-8")
    manager = SkillManager(database)
    card = manager.create_version("agent.patch", name="Patch timeout", description="",
        instructions="Patch exactly the timeout literal; retain other bytes.", allowed_tools=["patch_file"])
    manager.promote(card.skill_id, 1, "SHADOW")
    manager.promote(card.skill_id, 1, "TRUSTED")
    workspaces = tmp_path / "workspaces"
    workspaces.mkdir()
    return database, task, card, _registry(), workspaces


def _create(setup, **kwargs):
    connection, task, card, _, workspaces = setup
    return create_agent_episode(connection, task, card.ref, workspaces,
        "offline_static", "offline", **kwargs)


def _propose(setup, episode, plan=None, adapter=None):
    connection, task, _, registry, _ = setup
    return propose_next_attempt(connection, episode.episode_id, task, registry,
        adapter or StaticPlanningAdapter(json.dumps(plan or _plan())))


def _execute(setup, episode, proposal, approval=None):
    connection, task, _, registry, _ = setup
    return execute_approved_attempt(connection, episode.episode_id, proposal.proposal_id,
        proposal.plan_sha256 if approval is None else approval, task, registry)


def _reject_insert(connection, table, failure):
    if failure == "COMMIT":
        inserted = []
        def authorizer(action, first, second, database_name, source):
            if action == sqlite3.SQLITE_INSERT and first == table and database_name == "main":
                inserted.append(True)
            if inserted and action == sqlite3.SQLITE_TRANSACTION and first == "COMMIT":
                return sqlite3.SQLITE_DENY
            return sqlite3.SQLITE_OK
        connection.set_authorizer(authorizer)
    else:
        expression = "RAISE(IGNORE)" if failure == "IGNORE" else "RAISE(ABORT,'injected failure')"
        connection.execute(f"CREATE TEMP TRIGGER agent_test_reject BEFORE INSERT ON main.{table} "
                           f"BEGIN SELECT {expression}; END")


def _rewrite(connection, table, assignment, parameters=()):
    """Offline corruption fixture; restore byte-identical immutability guards."""
    guards = list(connection.execute("SELECT name,sql FROM main.sqlite_master "
        "WHERE type='trigger' AND tbl_name=? AND sql LIKE '%BEFORE UPDATE%'", (table,)))
    assert guards
    for name, _ in guards:
        connection.execute(f'DROP TRIGGER main."{name}"')
    old = connection.execute("PRAGMA ignore_check_constraints").fetchone()[0]
    connection.execute("PRAGMA ignore_check_constraints=ON")
    try:
        connection.execute(f"UPDATE main.{table} SET {assignment}", parameters)
    finally:
        connection.execute(f"PRAGMA ignore_check_constraints={old}")
        for _, sql in guards:
            connection.execute(sql)


def _insert_row(connection, table, value, *, replace=False):
    verb = "INSERT OR REPLACE" if replace else "INSERT"
    return connection.execute(f"{verb} INTO main.{table}(" + ",".join(value)
        + ") VALUES (" + ",".join("?" for _ in value) + ")", tuple(value.values()))


@pytest.mark.parametrize("stage", [1, 2, 3])
def test_agent_schema_requires_all_previous_migrations(database, stage):
    if stage >= 2:
        initialize_skill_schema(database)
    if stage >= 3:
        initialize_skill_binding_schema(database)
    before = _schemas(database)
    with pytest.raises((ValueError, sqlite3.DatabaseError)):
        initialize_agent_episode_schema(database)
    assert _schemas(database) == before
    assert not database.in_transaction


def test_agent_schema_is_explicit_idempotent_and_preserves_pragmas(database):
    initialize_skill_schema(database)
    initialize_skill_binding_schema(database)
    initialize_skill_planning_schema(database)
    assert not database.execute("SELECT 1 FROM sqlite_master WHERE name='agent_episodes'").fetchall()
    names = ("foreign_keys", "recursive_triggers", "synchronous", "busy_timeout", "journal_mode")
    before = {name: database.execute(f"PRAGMA {name}").fetchone()[0] for name in names}
    initialize_agent_episode_schema(database)
    schema = _schemas(database)
    initialize_agent_episode_schema(database)
    assert _schemas(database) == schema
    assert {name: database.execute(f"PRAGMA {name}").fetchone()[0] for name in names} == before


@pytest.mark.parametrize("failure", ["foreign_keys", "weak_table", "weak_trigger", "COMMIT"])
def test_agent_schema_failure_is_atomic(database, failure):
    initialize_skill_schema(database)
    initialize_skill_binding_schema(database)
    initialize_skill_planning_schema(database)
    if failure == "foreign_keys":
        database.execute("PRAGMA foreign_keys=OFF")
    elif failure == "weak_table":
        database.execute("CREATE TABLE agent_episodes(episode_id TEXT PRIMARY KEY)")
    elif failure == "weak_trigger":
        initialize_agent_episode_schema(database)
        name = database.execute("SELECT name FROM sqlite_master WHERE type='trigger' "
            "AND tbl_name='agent_episodes'").fetchone()[0]
        database.execute(f'DROP TRIGGER "{name}"')
    else:
        database.set_authorizer(lambda action, first, second, name, source:
            sqlite3.SQLITE_DENY if action == sqlite3.SQLITE_TRANSACTION and first == "COMMIT"
            else sqlite3.SQLITE_OK)
    before = _schemas(database)
    try:
        with pytest.raises((ValueError, sqlite3.DatabaseError)):
            initialize_agent_episode_schema(database)
    finally:
        database.set_authorizer(None)
    assert _schemas(database) == before
    assert not database.in_transaction


@pytest.mark.parametrize("table", ALL_TABLES)
@pytest.mark.parametrize("kind", ["TABLE", "VIEW"])
def test_agent_schema_rejects_case_insensitive_temp_shadowing(setup, table, kind):
    connection, _, _, _, _ = setup
    sql = (f'CREATE TEMP TABLE "{table.upper()}"(x)' if kind == "TABLE"
           else f'CREATE TEMP VIEW "{table.upper()}" AS SELECT 1 AS x')
    connection.execute(sql)
    before = _schemas(connection)
    with pytest.raises(ValueError, match="TEMP|shadow"):
        initialize_agent_episode_schema(connection)
    assert _schemas(connection) == before


def test_duplicate_episode_identity_does_not_overwrite_pinned_inputs(setup):
    connection, _, _, _, _ = setup
    first = _create(setup, episode_id="episode_duplicate")
    before = _facts(connection)
    with pytest.raises((ValueError, sqlite3.IntegrityError)):
        _create(setup, episode_id=first.episode_id, max_attempts=5)
    assert _facts(connection) == before


@pytest.mark.parametrize("table", NEW_TABLES)
@pytest.mark.parametrize("recursive", [0, 1])
@pytest.mark.parametrize("operation", ["UPDATE", "DELETE", "REPLACE"])
def test_agent_committed_history_rejects_update_delete_and_replace(setup, table, recursive, operation):
    connection, _, _, _, _ = setup
    episode = _create(setup)
    proposal = _propose(setup, episode)
    _execute(setup, episode, proposal)
    connection.execute(f"PRAGMA recursive_triggers={recursive}")
    before = _facts(connection)
    if operation == "UPDATE":
        field = {"agent_episodes": "created_at", "agent_attempts": "allocated_at",
                 "agent_attempt_facts": "recorded_at", "agent_dispatches": "reserved_at"}[table]
        sql, arguments = f"UPDATE {table} SET {field}='altered'", ()
    elif operation == "DELETE":
        sql, arguments = f"DELETE FROM {table}", ()
    else:
        row = connection.execute(f"SELECT * FROM {table}").fetchone()
        sql = (f"INSERT OR REPLACE INTO {table}(" + ",".join(row.keys()) + ") VALUES ("
               + ",".join("?" for _ in row) + ")")
        arguments = tuple(row)
    with pytest.raises(sqlite3.IntegrityError):
        connection.execute(sql, arguments)
    assert _facts(connection) == before


@pytest.mark.parametrize("recursive", [0, 1])
def test_replace_cannot_steal_a_proposal_using_a_different_attempt_primary_key(setup, recursive):
    connection, _, _, _, _ = setup
    first = _create(setup)
    _propose(setup, first)
    second = _create(setup)
    # A SQL writer can provide malformed context. Regardless of its later
    # semantic rejection, it must not be able to erase committed older facts.
    allocated = dict(connection.execute("SELECT * FROM agent_attempts WHERE episode_id=?",
        (first.episode_id,)).fetchone())
    allocated["episode_id"] = second.episode_id
    _insert_row(connection, "agent_attempts", allocated)
    replacement = dict(connection.execute("SELECT * FROM agent_attempt_facts WHERE episode_id=?",
        (first.episode_id,)).fetchone())
    replacement["episode_id"] = second.episode_id
    connection.execute(f"PRAGMA recursive_triggers={recursive}")
    before = _facts(connection)
    with pytest.raises(sqlite3.IntegrityError):
        _insert_row(connection, "agent_attempt_facts", replacement, replace=True)
    assert _facts(connection) == before


@pytest.mark.parametrize("collision", ["reserved_run_id", "workspace_path"])
@pytest.mark.parametrize("recursive", [0, 1])
def test_replace_cannot_erase_another_committed_dispatch_through_unique_alias(setup, collision, recursive):
    connection, _, _, _, workspaces = setup
    first, second = _create(setup), _create(setup)
    p1, p2 = _propose(setup, first), _propose(setup, second)
    original = {"episode_id": first.episode_id, "attempt_no": 1,
        "proposal_id": p1.proposal_id, "approved_plan_sha256": p1.plan_sha256,
        "reserved_run_id": "run_original", "workspace_path": str(workspaces / first.episode_id / "attempt_001"),
        "reserved_at": first.created_at}
    _insert_row(connection, "agent_dispatches", original)
    replacement = {"episode_id": second.episode_id, "attempt_no": 1,
        "proposal_id": p2.proposal_id, "approved_plan_sha256": p2.plan_sha256,
        "reserved_run_id": "run_replacement", "workspace_path": str(workspaces / second.episode_id / "attempt_001"),
        "reserved_at": second.created_at}
    replacement[collision] = original[collision]
    connection.execute(f"PRAGMA recursive_triggers={recursive}")
    before = _facts(connection)
    with pytest.raises(sqlite3.IntegrityError):
        _insert_row(connection, "agent_dispatches", replacement, replace=True)
    assert _facts(connection) == before


def test_direct_sql_cannot_skip_attempt_sequence_or_exceed_budget(setup):
    connection, _, _, _, _ = setup
    episode = _create(setup, max_attempts=1)
    _propose(setup, episode)
    original = dict(connection.execute("SELECT * FROM agent_attempts").fetchone())
    for number in (2, 3):
        candidate = {**original, "attempt_no": number}
        with pytest.raises(sqlite3.IntegrityError):
            _insert_row(connection, "agent_attempts", candidate)
    assert connection.execute("SELECT COUNT(*) FROM agent_attempts").fetchone()[0] == 1


@pytest.mark.parametrize("table", NEW_TABLES + ("plan_run_links",))
@pytest.mark.parametrize("failure", ["ABORT", "IGNORE", "COMMIT"])
def test_agent_real_sqlite_write_failures_never_claim_or_execute_tool(setup, table, failure):
    connection, task, _, _, workspaces = setup
    episode = None if table == "agent_episodes" else _create(setup)
    proposal = (_propose(setup, episode) if table in ("agent_dispatches", "plan_run_links") else None)
    seed_before = _files(task.parent)
    _reject_insert(connection, table, failure)
    try:
        with pytest.raises((ValueError, sqlite3.DatabaseError)):
            if table == "agent_episodes":
                _create(setup)
            elif table in ("agent_attempts", "agent_attempt_facts"):
                _propose(setup, episode)
            else:
                _execute(setup, episode, proposal)
    finally:
        connection.set_authorizer(None)
    assert not connection.in_transaction
    assert connection.execute(f"SELECT COUNT(*) FROM {table}").fetchone()[0] == 0
    assert connection.execute("SELECT COUNT(*) FROM events").fetchone()[0] == 0
    assert connection.execute("SELECT COUNT(*) FROM skill_invocation_bindings").fetchone()[0] == 0
    assert _files(task.parent) == seed_before
    if table == "plan_run_links":
        assert connection.execute("SELECT COUNT(*) FROM agent_dispatches").fetchone()[0] == 1
        assert connection.execute("SELECT status,ended_at FROM runs").fetchone()["status"] == "RUNNING"
        assert inspect_agent_episode(connection, episode.episode_id)["state"] == "HALTED_UNKNOWN"
        for config in workspaces.rglob("config.json"):
            assert config.read_bytes() == (task.parent / "seed/config.json").read_bytes()
    else:
        assert connection.execute("SELECT COUNT(*) FROM runs").fetchone()[0] == 0


@pytest.mark.parametrize("operation", ["initialize", "create", "propose", "execute", "inspect"])
def test_agent_apis_reject_and_preserve_active_caller_transaction(setup, operation):
    connection, task, _, registry, _ = setup
    episode = _create(setup)
    proposal = _propose(setup, episode)
    connection.execute("CREATE TEMP TABLE caller_work(value)")
    connection.execute("BEGIN")
    connection.execute("INSERT INTO caller_work VALUES('owned')")
    calls = {
        "initialize": lambda: initialize_agent_episode_schema(connection),
        "create": lambda: _create(setup),
        "propose": lambda: propose_next_attempt(connection, episode.episode_id, task, registry,
            StaticPlanningAdapter(json.dumps(_plan()))),
        "execute": lambda: _execute(setup, episode, proposal),
        "inspect": lambda: inspect_agent_episode(connection, episode.episode_id),
    }
    try:
        with pytest.raises(ValueError, match="transaction"):
            calls[operation]()
        assert connection.in_transaction
        assert connection.execute("SELECT value FROM caller_work").fetchone()[0] == "owned"
    finally:
        connection.rollback()
    assert connection.execute("SELECT COUNT(*) FROM agent_dispatches").fetchone()[0] == 0
    assert connection.execute("SELECT COUNT(*) FROM runs").fetchone()[0] == 0


def test_attempt_allocation_is_durable_before_model_and_model_holds_no_transaction(setup):
    connection, _, _, _, _ = setup
    episode = _create(setup)
    database_path = connection.execute("PRAGMA database_list").fetchone()["file"]
    captures = []
    class Spy:
        adapter_name = "offline_static"
        model_id = "offline"
        def plan(self, request_json):
            assert not connection.in_transaction
            other = sqlite3.connect(database_path, isolation_level=None, timeout=0.2)
            try:
                assert other.execute("SELECT attempt_no FROM agent_attempts").fetchone()[0] == 1
                assert other.execute("SELECT COUNT(*) FROM agent_attempt_facts").fetchone()[0] == 0
                other.execute("BEGIN IMMEDIATE")
                other.rollback()
            finally:
                other.close()
            captures.append(request_json)
            return PlanningResponse(json.dumps(_plan()), self.adapter_name, self.model_id)
    proposal = _propose(setup, episode, adapter=Spy())
    assert captures == [proposal.request_json]
    assert connection.execute("SELECT attempt_no FROM agent_attempts").fetchone()[0] == 1
    assert connection.execute("SELECT COUNT(*) FROM runs").fetchone()[0] == 0


@pytest.mark.parametrize("invalid", ["not json", '{"schema_version":1,"steps":[]}'])
def test_failed_model_plan_consumes_attempt_and_stops_without_execution(setup, invalid):
    connection, task, _, _, workspaces = setup
    episode = _create(setup)
    source = _files(task.parent)
    with pytest.raises(ValueError):
        _propose(setup, episode, adapter=StaticPlanningAdapter(invalid))
    assert connection.execute("SELECT COUNT(*) FROM agent_attempts").fetchone()[0] == 1
    assert connection.execute("SELECT kind FROM agent_attempt_facts").fetchone()[0] == "PLANNING_FAILED"
    assert inspect_agent_episode(connection, episode.episode_id)["state"] == "PLANNING_FAILED"
    with pytest.raises(ValueError):
        _propose(setup, episode)
    assert connection.execute("SELECT COUNT(*) FROM agent_attempts").fetchone()[0] == 1
    assert connection.execute("SELECT COUNT(*) FROM runs").fetchone()[0] == 0
    assert connection.execute("SELECT COUNT(*) FROM events").fetchone()[0] == 0
    assert _files(task.parent) == source
    assert not list(workspaces.iterdir())


def test_proposal_only_prefix_is_unknown_and_cannot_be_executed_through_step3(setup):
    connection, task, _, registry, workspaces = setup
    episode = _create(setup)
    _reject_insert(connection, "agent_attempt_facts", "ABORT")
    with pytest.raises((ValueError, sqlite3.DatabaseError)):
        _propose(setup, episode)
    connection.execute("DROP TRIGGER temp.agent_test_reject")
    assert connection.execute("SELECT COUNT(*) FROM plan_proposals").fetchone()[0] == 1
    proposal_id = connection.execute("SELECT proposal_id FROM plan_proposals").fetchone()[0]
    proposal = get_plan_proposal(connection, proposal_id)
    assert inspect_agent_episode(connection, episode.episode_id)["state"] == "HALTED_UNKNOWN"
    with pytest.raises(ValueError):
        execute_approved_skill_plan(connection, proposal_id, proposal.plan_sha256,
            task, workspaces / "bypass", registry)
    assert connection.execute("SELECT COUNT(*) FROM runs").fetchone()[0] == 0
    assert not (workspaces / "bypass").exists()
    with pytest.raises(ValueError):
        _propose(setup, episode)


def test_episode_bound_v2_cannot_use_direct_step3_execution_before_dispatch(setup):
    connection, task, _, registry, workspaces = setup
    episode = _create(setup)
    proposal = _propose(setup, episode)
    with pytest.raises(ValueError):
        execute_approved_skill_plan(connection, proposal.proposal_id, proposal.plan_sha256,
            task, workspaces / "bypass", registry)
    assert connection.execute("SELECT COUNT(*) FROM runs").fetchone()[0] == 0
    assert connection.execute("SELECT COUNT(*) FROM agent_dispatches").fetchone()[0] == 0
    assert not (workspaces / "bypass").exists()
    run = _execute(setup, episode, proposal)
    assert run.status == "COMPLETED"


def test_explicit_approval_reservation_commits_before_existing_runner_starts(setup, monkeypatch):
    connection, _, _, _, _ = setup
    episode = _create(setup)
    proposal = _propose(setup, episode)
    from axis_evo import runner
    original = runner.run_task
    calls = []
    def observe(*args, **kwargs):
        assert not connection.in_transaction
        dispatch = connection.execute("SELECT * FROM agent_dispatches").fetchone()
        assert dispatch["proposal_id"] == proposal.proposal_id
        assert dispatch["approved_plan_sha256"] == proposal.plan_sha256
        assert dispatch["reserved_run_id"] == kwargs["run_id"]
        assert connection.execute("SELECT COUNT(*) FROM runs").fetchone()[0] == 0
        calls.append(dispatch["reserved_run_id"])
        return original(*args, **kwargs)
    monkeypatch.setattr(runner, "run_task", observe)
    run = _execute(setup, episode, proposal)
    assert calls == [run.run_id]
    before = _facts(connection)
    with pytest.raises(ValueError):
        _execute(setup, episode, proposal)
    assert _facts(connection) == before


@pytest.mark.parametrize("mismatch", ["uppercase", "another_digest", "another_proposal"])
def test_approval_cannot_substitute_digest_or_episode_proposal(setup, mismatch):
    connection, task, _, registry, workspaces = setup
    first, second = _create(setup), _create(setup)
    p1, p2 = _propose(setup, first), _propose(setup, second, _plan(15))
    if mismatch == "uppercase":
        assert p1.plan_sha256 != p1.plan_sha256.upper()
        proposal_id, digest = p1.proposal_id, p1.plan_sha256.upper()
    elif mismatch == "another_digest":
        proposal_id, digest = p1.proposal_id, p2.plan_sha256
    else:
        proposal_id, digest = p2.proposal_id, p2.plan_sha256
    with pytest.raises(ValueError):
        execute_approved_attempt(connection, first.episode_id, proposal_id, digest, task, registry)
    assert connection.execute("SELECT COUNT(*) FROM agent_dispatches").fetchone()[0] == 0
    assert connection.execute("SELECT COUNT(*) FROM runs").fetchone()[0] == 0
    assert not list(workspaces.iterdir())


def test_copied_initial_workspace_must_match_pinned_seed_before_any_execution_event(setup, monkeypatch):
    from axis_evo.sandbox import Sandbox
    connection, task, _, _, _ = setup
    episode = _create(setup)
    proposal = _propose(setup, episode)
    original = Sandbox.from_seed
    def externally_changed(cls, seed_dir, workspace_dir):
        sandbox = original(seed_dir, workspace_dir)
        (sandbox.root / "config.json").write_bytes(b'{"timeout": 999}\r\n')
        return sandbox
    monkeypatch.setattr(Sandbox, "from_seed", classmethod(externally_changed))
    with pytest.raises(ValueError):
        _execute(setup, episode, proposal)
    assert connection.execute("SELECT COUNT(*) FROM agent_dispatches").fetchone()[0] == 1
    assert connection.execute("SELECT COUNT(*) FROM runs").fetchone()[0] == 1
    assert connection.execute("SELECT COUNT(*) FROM plan_run_links").fetchone()[0] == 0
    assert connection.execute("SELECT COUNT(*) FROM events").fetchone()[0] == 0
    workspace = Path(connection.execute("SELECT workspace_path FROM runs").fetchone()[0])
    assert (workspace / "config.json").read_bytes() == b'{"timeout": 999}\r\n'
    assert (task.parent / "seed/config.json").read_bytes() == b'{"timeout": 10}\r\n'
    assert inspect_agent_episode(connection, episode.episode_id)["state"] == "HALTED_UNKNOWN"


def test_skill_corruption_after_proposal_prevents_dispatch_without_fake_downgrade(setup):
    connection, _, _, _, workspaces = setup
    episode = _create(setup)
    proposal = _propose(setup, episode)
    _rewrite(connection, "skill_versions", "card_sha256=?", ("0" * 64,))
    with pytest.raises(ValueError):
        _execute(setup, episode, proposal)
    assert connection.execute("SELECT COUNT(*) FROM agent_dispatches").fetchone()[0] == 0
    assert connection.execute("SELECT COUNT(*) FROM runs").fetchone()[0] == 0
    assert not list(workspaces.iterdir())
    assert inspect_agent_episode(connection, episode.episode_id)["state"] == "HALTED_INTEGRITY"


def test_two_attempts_use_fresh_original_seed_and_keep_failed_workspace(setup):
    connection, task, _, _, _ = setup
    episode = _create(setup)
    original_seed = (task.parent / "seed/config.json").read_bytes()
    first = _propose(setup, episode, _plan(15))
    failed = _execute(setup, episode, first)
    assert failed.status == "FAILED"
    failed_workspace = Path(failed.workspace_path)
    assert (failed_workspace / "config.json").read_bytes() == original_seed.replace(b'"timeout": 10', b'"timeout": 15')
    first_bytes = _files(failed_workspace)
    second = _propose(setup, episode, _plan(20))
    assert second.proposal_id != first.proposal_id
    request = json.loads(second.request_json)
    assert request["agent_feedback"]["previous_run_id"] == failed.run_id
    assert request["agent_feedback"]["prior_evidence"]["failure_kind"] == "VALIDATION_FAILED"
    successful = _execute(setup, episode, second)
    assert successful.status == "COMPLETED"
    assert successful.run_id != failed.run_id
    assert successful.workspace_path != failed.workspace_path
    assert (Path(successful.workspace_path) / "config.json").read_bytes() == original_seed.replace(b'"timeout": 10', b'"timeout": 20')
    assert (task.parent / "seed/config.json").read_bytes() == original_seed
    assert _files(failed_workspace) == first_bytes
    assert connection.execute("SELECT attempt_no FROM agent_attempts ORDER BY attempt_no").fetchall()[1][0] == 2
    assert inspect_agent_episode(connection, episode.episode_id)["state"] == "SUCCEEDED"
    with pytest.raises(ValueError):
        _propose(setup, episode)


@pytest.mark.parametrize("budget", [1, 2, 3, 5])
def test_attempt_budget_is_exhausted_at_exact_allocation_boundary(setup, budget):
    connection, _, _, _, _ = setup
    episode = _create(setup, max_attempts=budget)
    for index in range(budget):
        proposal = _propose(setup, episode, _plan(11 + index))
        assert _execute(setup, episode, proposal).status == "FAILED"
    report = inspect_agent_episode(connection, episode.episode_id)
    assert report["state"] == "BUDGET_EXHAUSTED"
    assert report["attempt_count"] == budget
    with pytest.raises(ValueError):
        _propose(setup, episode, _plan(20))
    assert connection.execute("SELECT COUNT(*) FROM agent_attempts").fetchone()[0] == budget
    assert connection.execute("SELECT COUNT(*) FROM runs").fetchone()[0] == budget


def test_repeated_plan_digest_is_retained_but_stalls_without_second_dispatch(setup):
    connection, _, _, _, _ = setup
    episode = _create(setup)
    first = _propose(setup, episode, _plan(15))
    _execute(setup, episode, first)
    try:
        repeated = _propose(setup, episode, _plan(15))
    except ValueError:
        repeated = None
    report = inspect_agent_episode(connection, episode.episode_id)
    assert report["state"] == "STALLED"
    assert report["attempt_count"] == 2
    assert connection.execute("SELECT COUNT(*) FROM plan_proposals").fetchone()[0] == 2
    assert connection.execute("SELECT COUNT(*) FROM agent_dispatches").fetchone()[0] == 1
    assert connection.execute("SELECT COUNT(*) FROM runs").fetchone()[0] == 1
    if repeated is not None:
        assert repeated.plan_sha256 == first.plan_sha256
        with pytest.raises(ValueError):
            _execute(setup, episode, repeated)
    with pytest.raises(ValueError):
        _propose(setup, episode, _plan(20))


@pytest.mark.parametrize("changed", ["task_goal", "seed_bytes", "empty_directory", "new_seed_file"])
@pytest.mark.parametrize("stage", ["propose", "execute"])
def test_pinned_task_and_seed_changes_stop_before_new_run(setup, changed, stage):
    connection, task, _, _, workspaces = setup
    episode = _create(setup)
    proposal = _propose(setup, episode) if stage == "execute" else None
    if changed == "task_goal":
        data = json.loads(task.read_text(encoding="utf-8"))
        data["goal"] = "Different task"
        task.write_text(json.dumps(data), encoding="utf-8")
    elif changed == "seed_bytes":
        (task.parent / "seed/config.json").write_bytes(b'{"timeout": 999}\r\n')
    elif changed == "empty_directory":
        (task.parent / "seed/empty_directory").rmdir()
    else:
        (task.parent / "seed/new.txt").write_text("new input", encoding="utf-8")
    before = _files(task.parent)
    with pytest.raises(ValueError):
        _execute(setup, episode, proposal) if proposal is not None else _propose(setup, episode)
    assert connection.execute("SELECT COUNT(*) FROM runs").fetchone()[0] == 0
    assert connection.execute("SELECT COUNT(*) FROM agent_dispatches").fetchone()[0] == 0
    assert _files(task.parent) == before
    assert not list(workspaces.iterdir())


def test_canonical_taskspec_formatting_change_keeps_episode_identity(setup):
    _, task, _, _, _ = setup
    episode = _create(setup)
    data = json.loads(task.read_text(encoding="utf-8"))
    task.write_text(json.dumps(data, indent=4, ensure_ascii=False), encoding="utf-8")
    proposal = _propose(setup, episode)
    assert _execute(setup, episode, proposal).status == "COMPLETED"


@pytest.mark.parametrize("location", ["seed", "assets"])
def test_episode_workspace_root_cannot_overwrite_source_inputs(setup, location):
    connection, task, card, _, _ = setup
    root = task.parent / "seed" if location == "seed" else task.parent
    before = _files(task.parent)
    with pytest.raises(ValueError):
        create_agent_episode(connection, task, card.ref, root, "offline_static", "offline")
    assert connection.execute("SELECT COUNT(*) FROM agent_episodes").fetchone()[0] == 0
    assert _files(task.parent) == before


@pytest.mark.parametrize("invalid", ["missing_task", "missing_seed", "seed_file", "../outside", "..\\outside", "C:\\outside"])
def test_episode_rejects_invalid_task_and_seed_before_persistence(setup, invalid, tmp_path):
    connection, task, card, _, workspaces = setup
    if invalid == "missing_task":
        task = task.parent / "does_not_exist.json"
    else:
        data = json.loads(task.read_text(encoding="utf-8"))
        if invalid == "missing_seed":
            data["workspace"]["seed_dir"] = "missing"
        elif invalid == "seed_file":
            data["workspace"]["seed_dir"] = "seed/config.json"
        else:
            (tmp_path / "outside").mkdir()
            data["workspace"]["seed_dir"] = invalid
        task.write_text(json.dumps(data), encoding="utf-8")
    with pytest.raises((ValueError, OSError)):
        create_agent_episode(connection, task, card.ref, workspaces, "offline_static", "offline")
    assert connection.execute("SELECT COUNT(*) FROM agent_episodes").fetchone()[0] == 0
    assert connection.execute("SELECT COUNT(*) FROM runs").fetchone()[0] == 0
    assert not list(workspaces.iterdir())


@pytest.mark.parametrize("bound", ["bytes", "entries"])
def test_episode_seed_limits_fail_without_partial_identity(setup, bound):
    from axis_evo.agent_episode_storage import MAX_SEED_BYTES, MAX_SEED_FILES
    connection, task, _, _, _ = setup
    seed = task.parent / "seed"
    if bound == "bytes":
        (seed / "large.bin").write_bytes(b"x" * (MAX_SEED_BYTES + 1))
    else:
        for index in range(MAX_SEED_FILES + 1):
            (seed / f"entry_{index:03d}.txt").write_bytes(b"")
    with pytest.raises(ValueError):
        _create(setup)
    assert connection.execute("SELECT COUNT(*) FROM agent_episodes").fetchone()[0] == 0


def test_external_seed_symlink_is_rejected_before_episode_persistence(setup, tmp_path):
    connection, task, _, _, _ = setup
    outside = tmp_path / "outside.txt"
    outside.write_bytes(b"outside original")
    link = task.parent / "seed/escape.txt"
    try:
        link.symlink_to(outside)
    except (OSError, NotImplementedError):
        pytest.skip("Creating symlinks requires OS support and Windows symlink privilege")
    with pytest.raises(ValueError):
        _create(setup)
    assert connection.execute("SELECT COUNT(*) FROM agent_episodes").fetchone()[0] == 0
    assert outside.read_bytes() == b"outside original"


def test_episode_workspace_symlink_redirection_is_rejected_before_dispatch(setup, tmp_path):
    connection, _, _, _, workspaces = setup
    episode = _create(setup)
    proposal = _propose(setup, episode)
    outside = tmp_path / "outside_workspace"
    outside.mkdir()
    (outside / "keep.txt").write_bytes(b"do not touch")
    try:
        _episode_directory(workspaces, episode.episode_id).symlink_to(outside, target_is_directory=True)
    except (OSError, NotImplementedError):
        pytest.skip("Creating symlinks requires OS support and Windows symlink privilege")
    with pytest.raises(ValueError):
        _execute(setup, episode, proposal)
    assert connection.execute("SELECT COUNT(*) FROM agent_dispatches").fetchone()[0] == 0
    assert connection.execute("SELECT COUNT(*) FROM runs").fetchone()[0] == 0
    assert _files(outside) == {"keep.txt": b"do not touch"}


def test_existing_attempt_destination_is_rejected_without_modifying_it(setup):
    connection, _, _, _, workspaces = setup
    episode = _create(setup)
    proposal = _propose(setup, episode)
    destination = _episode_directory(workspaces, episode.episode_id) / "attempt_001"
    destination.mkdir(parents=True)
    (destination / "keep.txt").write_bytes(b"operator artifact")
    with pytest.raises(ValueError):
        _execute(setup, episode, proposal)
    assert _files(destination) == {"keep.txt": b"operator artifact"}
    assert connection.execute("SELECT COUNT(*) FROM runs").fetchone()[0] == 0
    assert connection.execute("SELECT COUNT(*) FROM events").fetchone()[0] == 0


def test_episode_inspection_is_query_only_deterministic_and_does_not_mutate_facts(setup):
    connection, task, _, _, workspaces = setup
    episode = _create(setup)
    proposal = _propose(setup, episode)
    _execute(setup, episode, proposal)
    facts, source, work = _facts(connection), _files(task.parent), _files(workspaces)
    schema = _schemas(connection)
    connection.execute("PRAGMA query_only=ON")
    try:
        first = inspect_agent_episode(connection, episode.episode_id)
        assert inspect_agent_episode(connection, episode.episode_id) == first
        assert json.loads(json.dumps(first, allow_nan=False)) == first
        assert first["state"] == "SUCCEEDED"
        assert _facts(connection) == facts
        assert _schemas(connection) == schema
        assert _files(task.parent) == source
        assert _files(workspaces) == work
    finally:
        connection.execute("PRAGMA query_only=OFF")


@pytest.mark.parametrize("corruption", ["task_hash", "seed_hash", "card_hash", "feedback_hash", "approval_hash"])
def test_episode_corruption_halts_without_repair_or_new_execution(setup, corruption):
    connection, _, _, _, _ = setup
    episode = _create(setup)
    proposal = _propose(setup, episode, _plan(15))
    _execute(setup, episode, proposal)
    if corruption in ("task_hash", "seed_hash", "card_hash"):
        field = {"task_hash": "task_spec_sha256", "seed_hash": "seed_sha256", "card_hash": "card_sha256"}[corruption]
        _rewrite(connection, "agent_episodes", f"{field}=?", ("0" * 64,))
    elif corruption == "feedback_hash":
        _rewrite(connection, "agent_attempts", "feedback_sha256=?", ("0" * 64,))
    else:
        _rewrite(connection, "agent_dispatches", "approved_plan_sha256=?", ("0" * 64,))
    before = _facts(connection)
    report = inspect_agent_episode(connection, episode.episode_id)
    assert report["state"] == "HALTED_INTEGRITY"
    assert report["integrity_issues"]
    with pytest.raises(ValueError):
        _propose(setup, episode)
    assert _facts(connection) == before


@pytest.mark.parametrize("table,field", [
    ("agent_attempts", "feedback_sha256"), ("agent_dispatches", "reserved_run_id"),
])
def test_corrupt_blob_identity_is_integrity_failure_and_report_stays_json_native(setup, table, field):
    connection, _, _, _, _ = setup
    episode = _create(setup)
    proposal = _propose(setup, episode, _plan(15))
    _execute(setup, episode, proposal)
    _rewrite(connection, table, f"{field}=?", (b"\x00malformed evidence",))
    before = _facts(connection)
    report = inspect_agent_episode(connection, episode.episode_id)
    assert json.loads(json.dumps(report, allow_nan=False)) == report
    assert report["state"] == "HALTED_INTEGRITY"
    assert report["integrity_issues"]
    with pytest.raises(ValueError):
        _propose(setup, episode)
    assert _facts(connection) == before


def test_concurrent_proposals_cannot_allocate_same_or_later_attempt_while_model_pending(setup):
    connection, task, _, _, _ = setup
    episode = _create(setup)
    database_path = connection.execute("PRAGMA database_list").fetchone()["file"]
    entered, release = threading.Event(), threading.Event()
    requests = []
    class Blocking:
        adapter_name = "offline_static"
        model_id = "offline"
        def plan(self, request_json):
            requests.append(request_json)
            entered.set()
            assert release.wait(10), "concurrency test did not release model"
            return PlanningResponse(json.dumps(_plan()), self.adapter_name, self.model_id)
    def first():
        other = connect_database(database_path)
        try:
            return propose_next_attempt(other, episode.episode_id, task, _registry(), Blocking())
        finally:
            other.close()
    with ThreadPoolExecutor(max_workers=1) as pool:
        future = pool.submit(first)
        assert entered.wait(10), "first durable model allocation did not occur"
        try:
            with pytest.raises(ValueError):
                _propose(setup, episode)
            assert connection.execute("SELECT COUNT(*) FROM agent_attempts").fetchone()[0] == 1
        finally:
            release.set()
        assert future.result(timeout=10).proposal_id
    assert len(requests) == 1
    assert connection.execute("SELECT attempt_no FROM agent_attempts").fetchone()[0] == 1


def test_legacy_v1_generation_and_execution_do_not_need_agent_migration(database, tmp_path):
    initialize_skill_schema(database)
    initialize_skill_binding_schema(database)
    initialize_skill_planning_schema(database)
    assets = tmp_path / "legacy_assets"
    (assets / "seed").mkdir(parents=True)
    (assets / "seed/config.json").write_text('{"timeout": 10}', encoding="utf-8")
    task = assets / "task.json"
    task.write_text(json.dumps({"schema_version": 1, "task_id": "legacy_v1",
        "title": "Legacy", "goal": "Set timeout to 20", "workspace": {"seed_dir": "seed"},
        "acceptance": {"pytest": {"enabled": False, "args": []}, "file_assertions": [
            {"path": "config.json", "operator": "contains", "expected": '"timeout": 20'}]}}),
        encoding="utf-8")
    manager = SkillManager(database)
    card = manager.create_version("legacy.patch", name="Legacy", description="",
        instructions="Patch timeout", allowed_tools=["patch_file"])
    manager.promote(card.skill_id, 1, "SHADOW")
    manager.promote(card.skill_id, 1, "TRUSTED")
    registry = _registry()
    proposal = generate_skill_plan(database, task, card.ref, registry, StaticPlanningAdapter(json.dumps(_plan())))
    assert "request_schema_version" not in json.loads(proposal.request_json)
    assert get_plan_proposal(database, proposal.proposal_id) == proposal
    run = execute_approved_skill_plan(database, proposal.proposal_id, proposal.plan_sha256,
        task, tmp_path / "legacy_workspace", registry)
    assert run.status == "COMPLETED"
    assert not database.execute("SELECT 1 FROM sqlite_master WHERE name='agent_episodes'").fetchall()


def test_corrupt_blob_in_episode_inspection_remains_json_native_and_unverified(setup):
    connection, _, _, _, _ = setup
    episode = _create(setup)
    _propose(setup, episode)
    _rewrite(connection, "agent_attempts", "feedback_sha256=?", (b"a" * 64,))
    before = _facts(connection)
    connection.execute("PRAGMA query_only=ON")
    report = inspect_agent_episode(connection, episode.episode_id)
    assert report["state"] == "HALTED_INTEGRITY"
    assert report["evidence_verified"] is False
    assert report["attempts"][0]["feedback_sha256"] is None
    assert json.loads(json.dumps(report, allow_nan=False)) == report
    assert _facts(connection) == before


@pytest.mark.parametrize("manifest", [[], {"schema_version": True, "entries": []},
    {"schema_version": 1, "entries": [{"path": "../escape", "type": "directory"}]},
    {"schema_version": 1, "entries": [{"path": "a/b", "type": "directory"}]},
    {"schema_version": 1, "entries": [{"path": "a", "type": "directory"}, {"path": "a", "type": "directory"}]},
    {"schema_version": 1, "entries": [{"path": "a", "type": "file", "size_bytes": True, "sha256": "0" * 64}]},
    {"schema_version": 1, "entries": [{"path": "a", "type": "file", "size_bytes": 1048577, "sha256": "0" * 64}]}])
def test_invalid_seed_manifest_with_matching_hash_is_still_integrity_failure(setup, manifest):
    connection, _, _, _, _ = setup
    episode = _create(setup)
    text = canonical_json_bytes(manifest).decode()
    _rewrite(connection, "agent_episodes", "seed_manifest_json=?,seed_sha256=?",
        (text, hashlib.sha256(text.encode()).hexdigest()))
    before = _facts(connection)
    report = inspect_agent_episode(connection, episode.episode_id)
    assert report["state"] == "HALTED_INTEGRITY"
    assert report["evidence_verified"] is False
    with pytest.raises(ValueError):
        _propose(setup, episode)
    assert _facts(connection) == before
