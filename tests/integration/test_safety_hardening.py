"""Gate A regressions on disposable files and real SQLite coordinators."""

from concurrent.futures import ThreadPoolExecutor
from dataclasses import asdict
import hashlib
import json
import os
from pathlib import Path
import platform
import sqlite3
import subprocess
import sys
from threading import Barrier
import traceback

import pytest

from axis_evo import sandbox as sandbox_module, tools
from axis_evo.hashing import canonical_json_bytes
from axis_evo.inspector import inspect_run
from axis_evo.models import PlanStep
from axis_evo.sandbox import Sandbox
from axis_evo.skill_card import SkillSource
from axis_evo.skill_manager import SkillIntegrityError, SkillManager
from axis_evo.skill_storage import initialize_skill_schema
from axis_evo.storage import append_event, connect_database, create_run
from axis_evo.tools import PatchFileTool, ReadFileTool, WriteFileTool, execute_tool_call

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from safety_worker import ROOT, _environment, prepare_run, race_probe


@pytest.mark.parametrize("tool", [ReadFileTool(), WriteFileTool(), PatchFileTool()])
@pytest.mark.parametrize("late", [False, True])
def test_builtin_rejects_hardlinks_without_external_access(tmp_path, tool, late):
    root = tmp_path / "workspace"
    root.mkdir()
    outside = tmp_path / "outside"
    outside.write_bytes(b"private old")
    sandbox = Sandbox(root) if late else None
    os.link(outside, root / "target")
    sandbox = sandbox or Sandbox(root)
    args = {"path": "target"}
    if tool.name == "write_file":
        args["content"] = "changed"
    if tool.name == "patch_file":
        args.update(old="old", new="new")
    with pytest.raises(ValueError, match="hard-linked"):
        tool.execute(sandbox, args)
    with pytest.raises(ValueError, match="hard-linked"):
        sandbox.observe_file("target")
    assert outside.read_bytes() == b"private old"


@pytest.mark.parametrize("tool", [ReadFileTool(), WriteFileTool(), PatchFileTool()])
def test_file_replaced_with_hardlink_before_open_is_rejected(tmp_path, monkeypatch, tool):
    root = tmp_path / "workspace"
    root.mkdir()
    target, outside = root / "target", tmp_path / "outside"
    target.write_bytes(b"inside old")
    outside.write_bytes(b"private old")
    sandbox = Sandbox(root)
    real_open, replaced = os.open, []

    def replacement(path, *args, **kwargs):
        if str(path) in {str(target), target.name} and not replaced:
            replaced.append(True)
            target.unlink()
            os.link(outside, target)
        return real_open(path, *args, **kwargs)

    monkeypatch.setattr(sandbox_module.os, "open", replacement)
    args = {"path": "target"}
    if tool.name == "write_file":
        args["content"] = "changed"
    if tool.name == "patch_file":
        args.update(old="old", new="new")
    with pytest.raises(ValueError, match="hard-linked"):
        tool.execute(sandbox, args)
    assert replaced and outside.read_bytes() == b"private old"


def test_ordinary_files_still_support_all_operations(tmp_path):
    sandbox = Sandbox(tmp_path)
    assert WriteFileTool().execute(sandbox, {"path": "target", "content": "a old\r\n"}).status == "SUCCESS"
    assert PatchFileTool().execute(sandbox, {"path": "target", "old": "old", "new": "new"}).status == "SUCCESS"
    assert ReadFileTool().execute(sandbox, {"path": "target"}).result["content"] == "a new\r\n"


@pytest.mark.skipif(os.name != "nt", reason="Windows junction compatibility")
def test_external_junction_parent_rejected(tmp_path):
    root, outside = tmp_path / "workspace", tmp_path / "outside"
    root.mkdir()
    outside.mkdir()
    (outside / "target").write_bytes(b"private")
    junction = root / "redirect"
    result = subprocess.run(["cmd", "/c", "mklink", "/J", str(junction), str(outside)],
                            capture_output=True, timeout=10)
    assert result.returncode == 0, result.stderr
    try:
        with pytest.raises(ValueError):
            WriteFileTool().execute(Sandbox(root), {"path": "redirect/target", "content": "changed"})
        assert (outside / "target").read_bytes() == b"private"
    finally:
        junction.rmdir()  # unlink junction only; never recurse into its target


@pytest.mark.skipif(os.name != "nt", reason="Windows directory handle pinning")
def test_parent_cannot_be_replaced_between_validation_and_open(tmp_path, monkeypatch):
    root = tmp_path / "workspace"
    root.mkdir()
    parent = root / "parent"
    parent.mkdir()
    sandbox = Sandbox(root)
    real_open, attempts = os.open, []

    def redirect(path, *args, **kwargs):
        if str(path) == str(parent / "new.txt"):
            attempts.append(True)
            parent.rename(root / "renamed")
        return real_open(path, *args, **kwargs)

    monkeypatch.setattr(sandbox_module.os, "open", redirect)
    result = WriteFileTool().execute(sandbox, {"path": "parent/new.txt", "content": "value"})
    assert result.status == "FAILED"
    assert attempts and not (parent / "new.txt").exists() and not (root / "renamed").exists()


@pytest.mark.parametrize("mutating", [False, True])
def test_two_connections_admit_one_invocation(tmp_path, mutating):
    root = tmp_path / "workspace"
    root.mkdir()
    (root / "target").write_bytes(b"before")
    path = tmp_path / "facts.sqlite3"
    prepare_run(path, root, planned=False)
    barrier, executed = Barrier(2), []

    class Tool:
        name = "write_file" if mutating else "read_file"

        def declared_targets(self, args):
            barrier.wait(timeout=10)
            return ["target"] if mutating else []

        def execute(self, sandbox, args):
            from axis_evo.models import ToolResult
            executed.append(1)
            return ToolResult("SUCCESS", "counted", 0.0)

    Tool.mutating = mutating

    def invoke(_):
        c = connect_database(path)
        try:
            return execute_tool_call(c, "run_safety", Sandbox(root), Tool(), PlanStep("s", Tool.name, {}), "same").status
        except ValueError:
            return "REJECTED"
        finally:
            c.close()

    with ThreadPoolExecutor(2) as pool:
        assert sorted(pool.map(invoke, range(2))) == ["REJECTED", "SUCCESS"]
    assert len(executed) == 1
    c = connect_database(path)
    try:
        rows = [r[0] for r in c.execute("SELECT event_type FROM events ORDER BY seq")]
        assert rows == (["FILE_OBSERVED", "TOOL_INTENT", "FILE_OBSERVED", "TOOL_RESULT"] if mutating else ["TOOL_INTENT", "TOOL_RESULT"])
        assert inspect_run(c, "run_safety")["trace"]["consistent"]
    finally:
        c.close()


def test_two_processes_admit_one_with_matching_step_planned(tmp_path):
    result = race_probe(ROOT / "src", tmp_path / "race", "hardened")
    assert result["actual_executions"] == 1
    assert result["event_counts"] == {"STEP_PLANNED": 1, "FILE_OBSERVED": 2, "TOOL_INTENT": 1, "TOOL_RESULT": 1}


def test_committed_pre_claim_survives_hard_exit_and_cannot_be_reused(tmp_path):
    root = tmp_path / "workspace"
    root.mkdir()
    (root / "ordinary.txt").write_bytes(b"before")
    path = tmp_path / "facts.sqlite3"
    prepare_run(path, root)
    child = subprocess.run([sys.executable, str(ROOT / "tests/safety_worker.py"), "crash-after-claim", str(path), str(root)],
                           env=_environment(ROOT / "src"), capture_output=True, timeout=15)
    assert child.returncode == 79, child.stderr
    c = connect_database(path)
    try:
        assert [r[0] for r in c.execute("SELECT event_type FROM events ORDER BY seq")] == ["STEP_PLANNED", "FILE_OBSERVED"]
        with pytest.raises(ValueError, match="already been used"):
            execute_tool_call(c, "run_safety", Sandbox(root), WriteFileTool(),
                              PlanStep("different", "write_file", {"path": "ordinary.txt", "content": "bad"}), "call_safety")
        report = inspect_run(c, "run_safety")
        assert report["trace"]["consistent"]
        assert (root / "ordinary.txt").read_bytes() == b"before"
        assert not (root / "unexpected-execution.txt").exists()
    finally:
        c.close()


@pytest.mark.parametrize("event_type", ["TOOL_INTENT", "TOOL_RESULT"])
def test_duplicate_legacy_histories_fail_closed(tmp_path, task_spec, event_type):
    path = tmp_path / "facts.sqlite3"
    c = connect_database(path)
    run = create_run(c, task_spec, tmp_path, "probe")
    for _ in range(2):
        append_event(c, run.run_id, event_type, {}, tool_call_id="duplicate")
    before = tuple(c.execute("SELECT * FROM events"))
    c.close()
    with pytest.raises(sqlite3.IntegrityError, match="duplicate historical"):
        connect_database(path)
    raw = sqlite3.connect(path)
    try:
        assert list(raw.execute("SELECT * FROM events")) == [tuple(r) for r in before]
    finally:
        raw.close()


def test_query_only_inspector_does_not_mutate(database, task_spec, tmp_path):
    run = create_run(database, task_spec, tmp_path, "probe")
    before = database.total_changes
    database.execute("PRAGMA query_only=ON")
    try:
        first = inspect_run(database, run.run_id)
        assert first == inspect_run(database, run.run_id)
        assert database.total_changes == before
    finally:
        database.execute("PRAGMA query_only=OFF")


@pytest.mark.parametrize("shadow", ["runs", "events"])
def test_invocation_rejects_temp_fact_shadowing(database, task_spec, tmp_path, shadow):
    run = create_run(database, task_spec, tmp_path, "probe")
    database.execute(f"CREATE TEMP TABLE {shadow} (unrelated TEXT)")
    with pytest.raises(sqlite3.IntegrityError, match="TEMP shadowing"):
        execute_tool_call(database, run.run_id, Sandbox(tmp_path), WriteFileTool(),
                          PlanStep("s", "write_file", {"path": "target", "content": "bad"}), "call")
    assert database.execute("SELECT COUNT(*) FROM main.events").fetchone()[0] == 0
    assert not (tmp_path / "target").exists()


def test_ignored_first_admission_row_does_not_execute(database, task_spec, tmp_path):
    run = create_run(database, task_spec, tmp_path, "probe")
    database.execute("CREATE TEMP TRIGGER ignore_first BEFORE INSERT ON main.events BEGIN SELECT RAISE(IGNORE); END")
    with pytest.raises(sqlite3.IntegrityError, match="admission event insertion"):
        execute_tool_call(database, run.run_id, Sandbox(tmp_path), WriteFileTool(),
                          PlanStep("s", "write_file", {"path": "target", "content": "bad"}), "call")
    assert not database.in_transaction
    assert database.execute("SELECT COUNT(*) FROM events").fetchone()[0] == 0
    assert not (tmp_path / "target").exists()


@pytest.mark.parametrize("mode", ["rb", "wb", "r+b"])
def test_derived_paths_cannot_bypass_resolver(tmp_path, mode):
    path = Sandbox(tmp_path).resolve("target")
    derived = path.with_name("elsewhere")
    with pytest.raises(ValueError, match="derived workspace paths"):
        derived.open(mode)


def test_cross_skill_lineage_is_acyclic_but_real_cycle_is_rejected(database):
    initialize_skill_schema(database)
    manager = SkillManager(database)

    def create(name, source=SkillSource("MANUAL")):
        return manager.create_version(name, name=name, description="", instructions="instruction",
                                      allowed_tools=["read_file"], source=source)

    a1 = create("a")
    b1 = create("b", SkillSource("DERIVED", a1.ref))
    a2 = create("a", SkillSource("DERIVED", b1.ref))
    assert manager.get_version("a", 2) == a2
    # Test-only damage creates a real cycle a.v2 -> b.v1 -> a.v2,
    # including its matching Card digest; it is not a legal lifecycle API.
    triggers = [r[0] for r in database.execute("SELECT sql FROM sqlite_master WHERE type='trigger' AND tbl_name='skill_versions'")]
    for row in list(database.execute("SELECT name FROM sqlite_master WHERE type='trigger' AND tbl_name='skill_versions'")):
        database.execute('DROP TRIGGER "' + row[0] + '"')
    data = b1.to_dict()
    data["source"] = SkillSource("DERIVED", a2.ref).to_dict()
    text = canonical_json_bytes(data).decode()
    database.execute("UPDATE skill_versions SET card_json=?,card_sha256=?,source_skill_version=2 WHERE skill_id='b'", (text, hashlib.sha256(text.encode()).hexdigest()))
    for sql in triggers:
        database.execute(sql)
    with pytest.raises(SkillIntegrityError, match="cycle"):
        manager.get_version("a", 2)


def test_repeated_cold_initialization_records_actual_outcomes(tmp_path):
    attempts, failures, modes = 0, [], []
    for batch in range(15):
        path = tmp_path / f"cold-{batch}.sqlite3"
        barrier = Barrier(8)

        def connect(_):
            barrier.wait(timeout=10)
            try:
                c = connect_database(path)
                try:
                    return c.execute("PRAGMA journal_mode").fetchone()[0], None
                finally:
                    c.close()
            except Exception as error:
                frame = traceback.extract_tb(error.__traceback__)[-1]
                return None, {"type": type(error).__name__, "message": str(error),
                              "location": f"{frame.name}:{frame.lineno}", "statement": frame.line}

        with ThreadPoolExecutor(8) as pool:
            for mode, failure in pool.map(connect, range(8)):
                attempts += 1
                if failure:
                    failures.append(failure)
                else:
                    modes.append(mode)
    evidence = {"platform": platform.platform(), "python": sys.version, "sqlite": sqlite3.sqlite_version,
                "attempts": attempts, "failures": failures, "journal_modes": sorted(set(modes))}
    output = tmp_path / "cold-init.json"
    output.write_text(json.dumps(evidence, indent=2), encoding="utf-8")
    assert not failures, evidence
