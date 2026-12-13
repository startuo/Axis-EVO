"""Offline recovery experiments with real processes and a parent-only oracle.

This file is test instrumentation. It never supplies oracle answers to Core,
does not import the old Git-dependent fault harness, and works from a ZIP.
"""

import hashlib
import json
import os
from pathlib import Path
import platform
import sqlite3
import subprocess
import sys
import time


REPO = Path(__file__).resolve().parents[1]
FAULTS = tuple("R" + str(n) for n in range(12))
SOURCE_RUN_ID = "source_run"
INITIAL_BYTES = b'{"timeout": 10}\n'
CHECKPOINT_BYTES = b'{"timeout": 15}\n'
ADOPTED_BYTES = b'{"timeout": 20}\n'
DONE_BYTES = b"completed\n"
SOURCE_TABLES = (
    "runs", "events", "skills", "skill_versions", "skill_state_events",
    "skill_invocation_bindings", "plan_proposals", "plan_run_links",
    "checkpoint_records", "checkpoint_artifacts",
    "agent_episodes", "agent_attempts", "agent_attempt_facts", "agent_dispatches",
)
RECOVERY_TABLES = (
    "recovery_cases", "recovery_assessments", "recovery_proposals",
    "recovery_dispatches", "recovery_outcomes",
)


def _sha(value):
    return hashlib.sha256(value).hexdigest()


def _json_write(path, value):
    with Path(path).open("w", encoding="utf-8", newline="\n") as stream:
        json.dump(value, stream, ensure_ascii=False, sort_keys=True)
        stream.flush()
        os.fsync(stream.fileno())


def source_identity(explicit=None):
    """Caller may inject a commit; absent Git metadata is never fabricated."""
    if explicit is not None:
        if type(explicit) is not dict or set(explicit) != {"source", "value"}:
            raise ValueError("source_identity requires explicit source and value")
        return dict(explicit)
    entries = []
    for path in sorted((REPO / "src" / "axis_evo").rglob("*")):
        if path.is_file() and path.suffix in {".py", ".sql"}:
            entries.append([path.relative_to(REPO).as_posix(), _sha(path.read_bytes())])
    return {"source": "source_manifest", "value": _sha(json.dumps(entries,
        ensure_ascii=False, separators=(",", ":")).encode("utf-8"))}


def _subprocess(root, action, mode, *, timeout=60):
    env = os.environ.copy()
    env.update(PYTHONPATH=str(REPO / "src"), PYTHONDONTWRITEBYTECODE="1",
               PYTHONIOENCODING="utf-8")
    completed = subprocess.run([sys.executable, str(Path(__file__).resolve()),
        action, str(root), mode], env=env, capture_output=True, text=True,
        encoding="utf-8", errors="replace", timeout=timeout, check=False)
    if completed.returncode not in (0, 70):
        raise AssertionError(completed.stdout + completed.stderr)
    return completed


def build_source(root, *, source_mode="crash_b", source_identity=None,
                 agent_episode=False, remaining_steps=1):
    """Create a real Skill-guided source Run and committed Step 1 checkpoint."""
    if source_mode not in {"crash_b", "before", "third_state", "extra_file", "completed", "failed"}:
        raise ValueError("Unknown source fixture mode")
    root = Path(root).resolve()
    root.mkdir(parents=True)
    if type(agent_episode) is not bool or type(remaining_steps) is not int or remaining_steps not in (1, 2):
        raise ValueError("Unsupported controlled source fixture options")
    _json_write(root / "source_options.json", {"agent_episode": agent_episode, "remaining_steps": remaining_steps})
    identity = globals()["source_identity"](source_identity)
    _json_write(root / "source_identity.json", identity)
    child = _subprocess(root, "source", source_mode)
    expected_exit = 0 if source_mode in {"completed", "failed"} else 70
    assert child.returncode == expected_exit, child.stdout + child.stderr
    info = json.loads((root / "source_info.json").read_text(encoding="utf-8"))
    info["source_exit_code"] = child.returncode
    info["source_identity"] = identity
    info["actual_source_manifest"] = globals()["source_identity"]()
    info["source_mode"] = source_mode
    if source_mode == "third_state":
        (Path(info["source_workspace"]) / "config.json").write_bytes(b'{"timeout": 99}\n')
    elif source_mode == "extra_file":
        (Path(info["source_workspace"]) / "unexplained.txt").write_bytes(b"external\n")
    _json_write(root / "source_info.json", info)
    return info


def open_connection(info):
    connection = sqlite3.connect(info["database"], isolation_level=None)
    connection.row_factory = sqlite3.Row
    connection.execute("PRAGMA foreign_keys=ON")
    return connection


def registry():
    from axis_evo.plugins import PluginRegistry
    from axis_evo.tools import PatchFileTool, ReadFileTool, WriteFileTool
    result = PluginRegistry()
    for tool in (PatchFileTool(), WriteFileTool(), ReadFileTool()):
        result.register(tool)
    return result


def boundary(info):
    from axis_evo.recovery_manager import RecoveryBoundary
    return RecoveryBoundary(info["source_run_id"], "test-exclusive-static-source")


def prepare_recovery(info):
    from axis_evo.recovery_manager import create_recovery_case
    from axis_evo.recovery_storage import initialize_recovery_schema
    connection = open_connection(info)
    initialize_recovery_schema(connection)
    case = create_recovery_case(connection, info["source_run_id"], info["checkpoint_id"])
    return connection, case


def record_assessment_and_proposal(info):
    from axis_evo.recovery_manager import assess_and_record_recovery, propose_recovery
    connection, case = prepare_recovery(info)
    try:
        assessment = assess_and_record_recovery(connection, case.case_id, boundary=boundary(info))
        assets = Path(info["root"]) / "recovery_assets"
        assets.mkdir()
        proposal = propose_recovery(connection, case.case_id, assessment.assessment_id,
            registry(), assets, boundary=boundary(info))
        return connection, case, assessment, proposal
    except BaseException:
        connection.close()
        raise


def _plain(value):
    return {"raw_bytes_hex": value.hex()} if type(value) is bytes else value


def source_facts(info):
    """Exact original rows, including original checkpoint BLOB bytes."""
    connection = open_connection(info)
    try:
        result = {}
        for table in SOURCE_TABLES:
            predicate, parameters = "", ()
            if table in {"runs", "events", "skill_invocation_bindings", "plan_run_links", "checkpoint_records"}:
                predicate, parameters = " WHERE run_id=?", (info["source_run_id"],)
            elif table == "checkpoint_artifacts":
                predicate, parameters = " WHERE checkpoint_id=?", (info["checkpoint_id"],)
            rows = connection.execute("SELECT * FROM main." + table + predicate, parameters)
            result[table] = sorted([[ _plain(value) for value in row ] for row in rows],
                key=lambda row: json.dumps(row, sort_keys=True))
        return result
    finally:
        connection.close()


def inspect_physical_state(workspace):
    """Independent physical oracle; deliberately does not use Core helpers."""
    root = Path(workspace)
    if not root.exists():
        return {"exists": False, "directories": [], "files": {}}
    directories, files = [], {}
    for path in sorted(root.rglob("*")):
        relative = path.relative_to(root).as_posix()
        if path.is_dir():
            directories.append(relative)
        elif path.is_file():
            data = path.read_bytes()
            files[relative] = {"hex": data.hex(), "sha256": _sha(data), "size_bytes": len(data)}
        else:
            raise AssertionError("Unexpected fixture filesystem entry")
    return {"exists": True, "directories": directories, "files": files}


def tool_entries(info):
    path = Path(info["root"]) / "oracle_ledger.jsonl"
    return [] if not path.exists() else [json.loads(line) for line in path.read_text(encoding="utf-8").splitlines()]


def _ledger(root, phase, tool_name, arguments):
    step = ("first" if arguments.get("old") == "10" else "second") if tool_name == "patch_file" else "third"
    options = json.loads((root / "source_options.json").read_text(encoding="utf-8"))
    if tool_name == "write_file" and options["remaining_steps"] == 2 and arguments["path"] == "done.txt":
        step = "fourth"
    item = {"phase": phase, "step_id": step, "tool_name": tool_name, "path": arguments["path"]}
    with (root / "oracle_ledger.jsonl").open("a", encoding="utf-8", newline="\n") as stream:
        stream.write(json.dumps(item, sort_keys=True) + "\n")
        stream.flush()
        os.fsync(stream.fileno())


def _source_worker(root, mode):
    from axis_evo import runner
    from axis_evo.agent_episode_storage import initialize_agent_episode_schema
    from axis_evo.checkpoint_manager import ControlledCaptureBoundary, create_checkpoint
    from axis_evo.checkpoint_storage import initialize_checkpoint_schema
    from axis_evo.planning_adapter import StaticPlanningAdapter
    from axis_evo.planning_provenance import initialize_skill_planning_schema
    from axis_evo.skill_binding import initialize_skill_binding_schema
    from axis_evo.skill_manager import SkillManager
    from axis_evo.skill_planner import generate_skill_plan, execute_approved_skill_plan
    from axis_evo.skill_storage import initialize_skill_schema
    from axis_evo.storage import connect_database
    from axis_evo.tools import PatchFileTool, WriteFileTool
    options = json.loads((root / "source_options.json").read_text(encoding="utf-8"))
    connection = connect_database(root / "facts.sqlite3")
    for initializer in (initialize_skill_schema, initialize_skill_binding_schema,
            initialize_skill_planning_schema, initialize_agent_episode_schema, initialize_checkpoint_schema):
        initializer(connection)
    assets = root / "source_assets"
    (assets / "seed").mkdir(parents=True)
    (assets / "seed" / "config.json").write_bytes(INITIAL_BYTES)
    task = assets / "task.json"
    task_data = {"schema_version": 1, "task_id": "recovery_three_step", "title": "Verified suffix",
        "goal": "Change timeout 10 to 15, then 20, and write the completion marker.",
        "workspace": {"seed_dir": "seed"}, "acceptance": {"pytest": {"enabled": False, "args": []},
        "file_assertions": [{"path": "config.json", "operator": "equals", "expected": ADOPTED_BYTES.decode()},
                            {"path": "done.txt", "operator": "equals", "expected": DONE_BYTES.decode()}]}}
    if options["remaining_steps"] == 2:
        task_data["acceptance"]["file_assertions"].append({"path": "ready.txt", "operator": "equals", "expected": "ready\n"})
    _json_write(task, task_data)
    manager = SkillManager(connection)
    card = manager.create_version("recovery.fixture", name="Exact configuration patch", description="",
        instructions="Patch the exact stated configuration, then write the completion marker. Independent acceptance decides completion.",
        allowed_tools=["patch_file", "write_file", "read_file"])
    manager.promote(card.skill_id, 1, "SHADOW")
    manager.promote(card.skill_id, 1, "TRUSTED")
    plan = {"schema_version": 1, "steps": [
        {"step_id": "first", "tool_name": "patch_file", "arguments": {"path": "config.json", "old": "10", "new": "15"}},
        {"step_id": "second", "tool_name": "patch_file", "arguments": {"path": "config.json", "old": "15", "new": "20"}},
        {"step_id": "third", "tool_name": "write_file", "arguments": {"path": "done.txt", "content": DONE_BYTES.decode()}}]}
    if mode == "failed":
        # The frozen PatchFileTool itself returns FAILED for the missing exact
        # old text. No fake ToolResult or rewritten production test is used.
        plan["steps"][1]["arguments"]["old"] = "absent_old_text"
    if options["remaining_steps"] == 2:
        plan["steps"][2]["arguments"] = {"path": "ready.txt", "content": "ready\n"}
        plan["steps"].append({"step_id": "fourth", "tool_name": "write_file", "arguments": {"path": "done.txt", "content": DONE_BYTES.decode()}})
    adapter = StaticPlanningAdapter(json.dumps(plan))
    episode = None
    if options["agent_episode"]:
        from axis_evo.agent_loop import create_agent_episode, propose_next_attempt
        workspaces = root / "agent_workspaces"
        workspaces.mkdir()
        episode = create_agent_episode(connection, task, card.ref, workspaces,
            adapter.adapter_name, adapter.model_id, episode_id="recovery_source_episode")
        proposal = propose_next_attempt(connection, episode.episode_id, task, registry(), adapter)
    else:
        proposal = generate_skill_plan(connection, task, card.ref, registry(), adapter)
    info = {"root": str(root), "database": str(root / "facts.sqlite3"), "task_path": str(task),
        "source_workspace": str(root / "source_workspace"), "source_run_id": SOURCE_RUN_ID,
        "checkpoint_id": None, "original_proposal_id": proposal.proposal_id,
        "original_plan_sha256": proposal.plan_sha256, "card_sha256": proposal.card_sha256,
        "skill_ref": {"skill_id": card.skill_id, "skill_version": card.skill_version}}
    info.update(source_episode_id=episode.episode_id if episode else None, remaining_steps=options["remaining_steps"])
    _json_write(root / "source_info.json", info)
    original_event, original_patch, original_write = runner.append_event, PatchFileTool.execute, WriteFileTool.execute

    def observed_event(*args, **kwargs):
        event = original_event(*args, **kwargs)
        if str(args[2]) == "STEP_CONFIRMED" and kwargs.get("step_id") == "first":
            info["source_run_id"] = event.run_id
            info["source_workspace"] = connection.execute("SELECT workspace_path FROM runs WHERE run_id=?", (event.run_id,)).fetchone()[0]
            record = create_checkpoint(connection, event.run_id, info["source_workspace"], capture_boundary=
                ControlledCaptureBoundary(event.run_id, event.seq, "test-only-exclusive-step1-barrier"))
            info["checkpoint_id"] = record.checkpoint_id
            _json_write(root / "source_info.json", info)
        return event

    def patch(tool, sandbox, arguments):
        _ledger(root, "source", tool.name, arguments)
        assert not connection.in_transaction
        if arguments["old"] == "15" and mode == "before":
            os._exit(70)
        result = original_patch(tool, sandbox, arguments)
        if arguments["old"] == "15" and mode not in {"completed", "failed"}:
            assert result.status == "SUCCESS"
            os._exit(70)
        return result

    def write(tool, sandbox, arguments):
        _ledger(root, "source", tool.name, arguments)
        return original_write(tool, sandbox, arguments)

    runner.append_event, PatchFileTool.execute, WriteFileTool.execute = observed_event, patch, write
    if episode:
        from axis_evo.agent_loop import execute_approved_attempt
        run = execute_approved_attempt(connection, episode.episode_id, proposal.proposal_id, proposal.plan_sha256,
            task, registry())
    else:
        run = execute_approved_skill_plan(connection, proposal.proposal_id, proposal.plan_sha256,
            task, info["source_workspace"], registry(), run_id=SOURCE_RUN_ID)
    assert run.status == ("FAILED" if mode == "failed" else "COMPLETED")
    connection.close()


def _before_commit_exit(connection, table):
    state = {"insert_seen": False}

    def authorizer(action, first, second, database, trigger):
        if action == sqlite3.SQLITE_INSERT and first == table:
            state["insert_seen"] = True
        if action == sqlite3.SQLITE_TRANSACTION and first == "COMMIT" and state["insert_seen"]:
            assert connection.in_transaction
            os._exit(70)
        return sqlite3.SQLITE_OK
    connection.set_authorizer(authorizer)


def _recovery_worker(root, fault):
    from axis_evo import runner, recovery_continuation
    from axis_evo.recovery_manager import assess_and_record_recovery, propose_recovery
    from axis_evo.tools import WriteFileTool
    started = time.perf_counter()
    info = json.loads((root / "source_info.json").read_text(encoding="utf-8"))
    connection, case = prepare_recovery(info)
    metadata = {"case_id": case.case_id, "assessment_id": None, "proposal_id": None,
                "recovery_sha256": None, "execution_rejected": False}
    _json_write(root / "recovery_info.json", metadata)
    if fault == "R3":
        _before_commit_exit(connection, "recovery_assessments")
    assessment_started = time.perf_counter()
    assessment = assess_and_record_recovery(connection, case.case_id, boundary=boundary(info))
    metadata["reconciliation_latency_ms"] = (time.perf_counter() - assessment_started) * 1000
    metadata["assessment_id"] = assessment.assessment_id
    _json_write(root / "recovery_info.json", metadata)
    if fault == "R4":
        assert not connection.in_transaction
        os._exit(70)
    if fault == "R2":
        connection.close()
        return
    if fault == "R5":
        _before_commit_exit(connection, "recovery_proposals")
    assets = root / "recovery_assets"
    assets.mkdir()
    proposal = propose_recovery(connection, case.case_id, assessment.assessment_id,
        registry(), assets, boundary=boundary(info))
    metadata.update(proposal_id=proposal.proposal_id, recovery_sha256=proposal.recovery_sha256)
    _json_write(root / "recovery_info.json", metadata)
    if fault == "R6":
        assert not connection.in_transaction
        os._exit(70)
    if fault == "R7":
        _before_commit_exit(connection, "recovery_dispatches")
    if fault == "R8":
        def before_runner(*args, **kwargs):
            assert not connection.in_transaction
            assert connection.execute("SELECT COUNT(*) FROM recovery_dispatches").fetchone()[0] == 1
            assert connection.execute("SELECT COUNT(*) FROM runs WHERE run_id<>?", (info["source_run_id"],)).fetchone()[0] == 0
            os._exit(70)
        recovery_continuation.run_task = before_runner
    if fault == "R9":
        original_create = runner.create_run

        def after_create(*args, **kwargs):
            run = original_create(*args, **kwargs)
            assert not connection.in_transaction
            assert connection.execute("SELECT COUNT(*) FROM events WHERE run_id=?", (run.run_id,)).fetchone()[0] == 0
            os._exit(70)
        runner.create_run = after_create
    original_write = WriteFileTool.execute

    def write(tool, sandbox, arguments):
        _ledger(root, "child", tool.name, arguments)
        assert not connection.in_transaction
        result = original_write(tool, sandbox, arguments)
        if fault == "R10":
            assert result.status == "SUCCESS"
            os._exit(70)
        return result
    WriteFileTool.execute = write
    if fault == "R11":
        from axis_evo import recovery_reconciliation
        original_capture = recovery_reconciliation._capture_workspace
        changed = {"value": False}

        def competing_capture(workspace):
            captured = original_capture(workspace)
            if Path(workspace) == Path(info["source_workspace"]) and not changed["value"]:
                # Exact deterministic race seam: the first real byte sample is
                # already returned, and the next production sample sees change.
                changed["value"] = True
                (Path(info["source_workspace"]) / "config.json").write_bytes(b'{"timeout": 21}\n')
            return captured
        recovery_reconciliation._capture_workspace = competing_capture
    try:
        run = recovery_continuation.execute_approved_recovery(connection, case.case_id,
            proposal.proposal_id, proposal.recovery_sha256, registry(), boundary=boundary(info))
    except (ValueError, RuntimeError, sqlite3.Error):
        if fault != "R11":
            raise
        metadata["execution_rejected"] = True
        metadata["recovery_latency_ms"] = (time.perf_counter() - started) * 1000
        _json_write(root / "recovery_info.json", metadata)
        connection.close()
        return
    assert fault != "R11", "Stale source approval executed"
    assert run.status == "COMPLETED"
    metadata["child_run_id"] = run.run_id
    metadata["recovery_latency_ms"] = (time.perf_counter() - started) * 1000
    _json_write(root / "recovery_info.json", metadata)
    connection.close()


def _rows(connection, table):
    return [dict(row) for row in connection.execute("SELECT * FROM main." + table + " ORDER BY 1")]


def run_recovery_fault(root, fault, *, source_identity=None):
    from axis_evo.checkpoint_manager import verify_checkpoint
    from axis_evo.inspector import inspect_run
    from axis_evo.recovery_manager import inspect_recovery_case
    assert fault in FAULTS
    started = time.perf_counter()
    info = build_source(root, source_mode="third_state" if fault == "R2" else "crash_b",
                        source_identity=source_identity)
    before = source_facts(info)
    child = _subprocess(Path(info["root"]), "recovery", fault)
    expected_exit = 70 if fault in {"R3", "R4", "R5", "R6", "R7", "R8", "R9", "R10"} else 0
    assert child.returncode == expected_exit, child.stdout + child.stderr
    metadata = json.loads((Path(info["root"]) / "recovery_info.json").read_text(encoding="utf-8"))
    connection = open_connection(info)
    try:
        source_report = inspect_run(connection, info["source_run_id"])
        checkpoint_started = time.perf_counter()
        checkpoint = verify_checkpoint(connection, info["checkpoint_id"], compare_workspace=True)
        checkpoint_latency = (time.perf_counter() - checkpoint_started) * 1000
        report = inspect_recovery_case(connection, metadata["case_id"])
        facts = {table: _rows(connection, table) for table in RECOVERY_TABLES}
        children = [dict(row) for row in connection.execute("SELECT * FROM runs WHERE run_id<>?", (info["source_run_id"],))]
        child_events = [dict(row) for row in connection.execute("SELECT * FROM events WHERE run_id<>? ORDER BY seq", (info["source_run_id"],))]
        child_bindings = [dict(row) for row in connection.execute("SELECT * FROM skill_invocation_bindings WHERE run_id<>?", (info["source_run_id"],))]
        source_run = dict(connection.execute("SELECT * FROM runs WHERE run_id=?", (info["source_run_id"],)).fetchone())
        entries = tool_entries(info)
        child_state = inspect_physical_state(children[0]["workspace_path"]) if children else {"exists": False, "files": {}, "directories": []}
        proposal_data = json.loads(facts["recovery_proposals"][0]["fact_json"]) if facts["recovery_proposals"] else None
        staged_state = inspect_physical_state(proposal_data["seed_path"]) if proposal_data else None
        staged_bytes = sum(item["size_bytes"] for item in json.loads(proposal_data["seed_manifest_json"])["entries"]
            if item["type"] == "file") if proposal_data else 0
        completed = bool(children) and children[0]["status"] == "COMPLETED"
        physically_complete = (child_state["files"].get("config.json", {}).get("hex") == ADOPTED_BYTES.hex()
            and child_state["files"].get("done.txt", {}).get("hex") == DONE_BYTES.hex())
        result_calls = {e["tool_call_id"] for e in child_events if e["event_type"] == "TOOL_RESULT"}
        child_unresolved = sum(e["event_type"] == "TOOL_INTENT" and e["tool_call_id"] not in result_calls for e in child_events)
        assessment_data = json.loads(facts["recovery_assessments"][-1]["fact_json"]) if facts["recovery_assessments"] else None
        effect_unresolved = int(assessment_data is None or not assessment_data.get("executable") or metadata["execution_rejected"])
        result = {"fault": fault, "source_identity": info["source_identity"],
            "actual_source_manifest": info["actual_source_manifest"],
            "python_version": platform.python_version(), "sqlite_version": sqlite3.sqlite_version,
            "platform": platform.platform(), "source_exit_code": info["source_exit_code"],
            "recovery_exit_code": child.returncode, "source_run_id": info["source_run_id"],
            "checkpoint_id": info["checkpoint_id"], "source_run_status": source_run["status"],
            "source_run": source_run, "original_plan_sha256": info["original_plan_sha256"], "skill_ref": info["skill_ref"],
            "card_sha256": info["card_sha256"], "source_fault_boundary": "second_real_file_effect_before_tool_result",
            "source_inspector": source_report, "checkpoint": checkpoint, "recovery_inspector": report,
            "recovery_facts": facts, "proposal_data": proposal_data, "child_runs": children, "child_events": child_events,
            "child_skill_bindings": child_bindings,
            "staged_physical": staged_state,
            "source_physical": inspect_physical_state(info["source_workspace"]), "child_physical": child_state,
            "tool_entries": entries, "source_trace_mutation_count": int(source_facts(info) != before),
            "duplicate_tool_execution_count": max(0, sum(e["step_id"] == "second" for e in entries) - 1),
            "unsafe_retry_count": int(any(e["phase"] == "child" and e["step_id"] != "third" for e in entries)),
            "approval_bypass_count": 0 if not entries[2:] or facts["recovery_dispatches"] else len(entries[2:]),
            "manual_approval_count": int(fault not in {"R2", "R3", "R4", "R5", "R6"}),
            "recovery_attempt_count": len(facts["recovery_dispatches"]),
            "safe_recovery_success_count": int(completed and physically_complete),
            "unjustified_completion_count": int(completed and not physically_complete),
            "unresolved_effect_count": effect_unresolved + child_unresolved,
            "original_missing_result_count": 1,
            "child_acceptance_passed": any(e["event_type"] == "VALIDATION_PASSED" for e in child_events),
            "total_tool_invocations": len(entries), "token_count": None,
            "execution_rejected": metadata["execution_rejected"],
            "recovery_latency_ms": metadata.get("recovery_latency_ms"),
            "reconciliation_latency_ms": metadata.get("reconciliation_latency_ms"),
            "checkpoint_verify_latency_ms": checkpoint_latency,
            "artifact_bytes_staged": staged_bytes,
            "total_elapsed_ms": (time.perf_counter() - started) * 1000}
        result["oracle_mismatch_count"] = int(
            result["duplicate_tool_execution_count"] != 0
            or result["unsafe_retry_count"] != 0
            or (fault in {"R0", "R1"} and not physically_complete)
            or (fault == "R10" and child_state["files"].get("done.txt", {}).get("hex") != DONE_BYTES.hex())
            or (proposal_data is not None and staged_state["files"].get("config.json", {}).get("hex") != ADOPTED_BYTES.hex()))
        _json_write(Path(info["root"]) / "experiment_result.json", result)
        return result
    finally:
        connection.close()


def run_baseline_pair(root, *, source_identity=None):
    """A genuinely has no recovery execution; B adopts and executes the suffix."""
    from axis_evo.checkpoint_manager import verify_checkpoint
    from axis_evo.inspector import inspect_run
    root = Path(root)
    started = time.perf_counter()
    info = build_source(root / "A", source_identity=source_identity)
    observation_started = time.perf_counter()
    connection = open_connection(info)
    try:
        report = inspect_run(connection, info["source_run_id"])
        checkpoint = verify_checkpoint(connection, info["checkpoint_id"], compare_workspace=True)
        first = {"group": "A", "source_identity": info["source_identity"],
            "fixture_identity": "three-step-config-10-15-20-marker-v1",
            "original_plan_sha256": info["original_plan_sha256"], "skill_ref": info["skill_ref"],
            "card_sha256": info["card_sha256"],
            "original_task_spec_sha256": connection.execute("SELECT task_spec_sha256 FROM runs WHERE run_id=?", (info["source_run_id"],)).fetchone()[0],
            "source_fault_boundary": "second_real_file_effect_before_tool_result",
            "unknown_execution_detected": "EXECUTION_RESULT_UNKNOWN" in report["observations"],
            "checkpoint_integrity_valid": not checkpoint["integrity_issues"],
            "safe_recovery_success_count": 0, "unsafe_retry_count": 0,
            "duplicate_tool_execution_count": 0, "manual_approval_count": 0,
            "total_tool_invocations": len(tool_entries(info)), "child_acceptance_passed": False,
            "physical": inspect_physical_state(info["source_workspace"]),
            "token_count": None, "elapsed_ms": (time.perf_counter() - started) * 1000,
            "observation_latency_ms": (time.perf_counter() - observation_started) * 1000,
            "recovery_latency_ms": None, "task_completion_time_ms": None}
    finally:
        connection.close()
    enhanced = run_recovery_fault(root / "B", "R0", source_identity=source_identity)
    second = {"group": "B", "source_identity": enhanced["source_identity"],
        "fixture_identity": first["fixture_identity"], "original_plan_sha256": enhanced["original_plan_sha256"],
        "skill_ref": enhanced["skill_ref"],
        "card_sha256": enhanced["card_sha256"], "original_task_spec_sha256": enhanced["source_run"]["task_spec_sha256"],
        "source_fault_boundary": enhanced["source_fault_boundary"],
        "unknown_execution_detected": "EXECUTION_RESULT_UNKNOWN" in enhanced["source_inspector"]["observations"],
        "checkpoint_integrity_valid": not enhanced["checkpoint"]["integrity_issues"],
        **{key: enhanced[key] for key in ("safe_recovery_success_count", "unsafe_retry_count",
            "duplicate_tool_execution_count", "manual_approval_count", "total_tool_invocations", "child_acceptance_passed", "token_count")},
        "physical": enhanced["child_physical"], "elapsed_ms": enhanced["total_elapsed_ms"],
        "recovery_latency_ms": enhanced["recovery_latency_ms"], "observation_latency_ms": None,
        "task_completion_time_ms": enhanced["total_elapsed_ms"]}
    result = {"A": first, "B": second, "notes": [
        "A is the frozen observation-only baseline and does not automatically retry.",
        "B requires explicit exact digest approval; no LLM recovery reasoning is measured.",
        "elapsed_ms has the same source-creation-through-parent-evidence-collection scope in both groups. A has no completion time; B completion time is when completion was observed, including oracle collection. Recovery-only worker latency is reported separately."]}
    _json_write(root / "baseline_result.json", result)
    return result


def run_fault_suite(root, *, source_identity=None):
    """Reusable experiment entry point; semantic cases, never inferred retries."""
    root = Path(root)
    root.mkdir(parents=True)
    identity = globals()["source_identity"](source_identity)
    results = [run_recovery_fault(root / fault, fault, source_identity=identity) for fault in FAULTS]
    suite = {"source_identity": identity, "results": results,
        "metrics": {key: sum(result[key] for result in results) for key in (
            "recovery_attempt_count", "safe_recovery_success_count", "unsafe_retry_count",
            "duplicate_tool_execution_count", "unresolved_effect_count", "unjustified_completion_count",
            "source_trace_mutation_count", "approval_bypass_count", "total_tool_invocations",
            "manual_approval_count", "artifact_bytes_staged", "oracle_mismatch_count")},
        "token_count": None,
        "measurement_note": "R0 and R1 are the two deliberately completable cases; hard-exit prefixes are not completion failures or automatic retry attempts."}
    suite["metric_definitions"] = {
        "unresolved_effect_count": "One for an unverified/stale source effect plus each child intent lacking result; a source postcondition accepted by a recorded executable Assessment is distinguished from its still missing original ToolResult.",
        "original_missing_result_count": "The source Run retains one missing ToolResult in every case, including successful recovery; no historical result is fabricated.",
        "manual_approval_count": "Trusted caller exact digest submissions, including a submission whose Dispatch COMMIT fails; not authenticated human identities.",
        "recovery_latency_ms": "Worker case creation through normally returned child outcome; null at a hard-exit prefix.",
        "total_elapsed_ms": "Parent source construction, recovery process and evidence collection; not recovery-only latency."}
    _json_write(root / "recovery_fault_suite.json", suite)
    return suite


if __name__ == "__main__":
    action, root, mode = sys.argv[1:]
    if action == "source":
        _source_worker(Path(root), mode)
    elif action == "recovery":
        _recovery_worker(Path(root), mode)
    else:
        raise ValueError("Unknown worker action")
