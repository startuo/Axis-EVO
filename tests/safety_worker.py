"""Private Gate A subprocess probes; every filesystem effect uses temporary data."""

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
import tempfile
import time


ROOT = Path(__file__).resolve().parents[1]


def _wait_file(path, timeout=15):
    deadline = time.monotonic() + timeout
    while not path.exists():
        if time.monotonic() > deadline:
            raise TimeoutError(f"synchronization timed out: {path.name}")
        time.sleep(0.01)


def _barrier(directory, participant):
    directory.mkdir(exist_ok=True)
    (directory / f"ready-{participant}").write_text("ready", encoding="utf-8")
    for index in range(2):
        _wait_file(directory / f"ready-{index}")


def _environment(source):
    env = os.environ.copy()
    env.update(PYTHONPATH=str(source), PYTHONIOENCODING="utf-8", PYTHONDONTWRITEBYTECODE="1")
    return env


def race_worker(database_path, workspace, directory, participant, phase):
    from axis_evo.models import PlanStep, ToolResult
    from axis_evo.sandbox import Sandbox
    from axis_evo.storage import connect_database
    from axis_evo import storage, tools

    connection = connect_database(database_path)
    directory, workspace = Path(directory), Path(workspace)

    if phase == "hardened":
        original_claim = storage._claim_tool_invocation

        def synchronized_claim(*args, **kwargs):
            _barrier(directory, participant)
            return original_claim(*args, **kwargs)

        storage._claim_tool_invocation = synchronized_claim
        if hasattr(tools, "_claim_tool_invocation"):
            tools._claim_tool_invocation = synchronized_claim

    class CountExecution:
        name = "count_execution"
        mutating = True

        def declared_targets(self, arguments):
            if phase == "baseline":
                _barrier(directory, participant)
            return ["ordinary.txt"]

        def execute(self, sandbox, arguments):
            assert not connection.in_transaction
            (directory / f"executed-{participant}").write_text("execute", encoding="utf-8")
            return ToolResult("SUCCESS", "execution counted", 0.0)

    try:
        result = tools.execute_tool_call(connection, "run_safety", Sandbox(workspace), CountExecution(),
            PlanStep("step_safety", "count_execution", {}), "call_safety")
        answer = {"participant": participant, "result": asdict(result), "error": None}
    except Exception as error:
        answer = {"participant": participant, "error": type(error).__name__, "message": str(error)}
    finally:
        connection.close()
    (directory / f"result-{participant}.json").write_text(json.dumps(answer), encoding="utf-8")
    return answer


def prepare_run(path, workspace, planned=True):
    from axis_evo.models import TaskSpec
    from axis_evo.storage import append_event, connect_database, create_run
    connection = connect_database(path)
    task = TaskSpec(1, "safety_test", "Disposable safety probe", "Exercise safety boundaries",
        {"seed_dir": "seed"}, {"pytest": {"enabled": False, "args": []}, "file_assertions": []})
    create_run(connection, task, workspace, "private_safety_probe", run_id="run_safety")
    if planned:
        append_event(connection, "run_safety", "STEP_PLANNED", {"tool_name": "count_execution", "arguments": {}},
            step_id="step_safety", tool_call_id="call_safety")
    connection.close()


def race_probe(source, base, phase):
    base = Path(base)
    base.mkdir()
    workspace = base / "workspace"
    workspace.mkdir()
    (workspace / "ordinary.txt").write_bytes(b"ordinary")
    database = base / "facts.sqlite3"
    prepare_run(database, workspace)
    directory = base / "barrier"
    directory.mkdir()
    processes = [subprocess.Popen([sys.executable, str(Path(__file__).resolve()), "race", str(database),
        str(workspace), str(directory), str(index), phase], env=_environment(source),
        stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True, encoding="utf-8") for index in range(2)]
    outputs = []
    for process in processes:
        try:
            stdout, stderr = process.communicate(timeout=25)
        except subprocess.TimeoutExpired:
            process.kill()
            stdout, stderr = process.communicate()
            raise AssertionError("race worker timed out: " + stdout + stderr)
        assert process.returncode == 0, stdout + stderr
        outputs.append(json.loads(stdout))
    connection = sqlite3.connect(database)
    try:
        counts = dict(connection.execute("SELECT event_type, COUNT(*) FROM events GROUP BY event_type"))
        events = [dict(zip(("event_type", "payload"), row)) for row in connection.execute(
            "SELECT event_type, payload_json FROM events ORDER BY seq")]
    finally:
        connection.close()
    return {"actual_executions": len(list(directory.glob("executed-*"))), "event_counts": counts,
        "events": events, "workers": outputs}


def baseline(source, output):
    from axis_evo.sandbox import Sandbox
    from axis_evo.tools import PatchFileTool, ReadFileTool, WriteFileTool

    with tempfile.TemporaryDirectory(prefix="axis-gate-a-old-") as temporary:
        base = Path(temporary)
        observations = []
        for tool in (ReadFileTool(), WriteFileTool(), PatchFileTool()):
            workspace = base / tool.name
            workspace.mkdir()
            external = base / f"{tool.name}-outside.txt"
            before = b"outside confidential ORIGINAL"
            external.write_bytes(before)
            alias = workspace / "target.txt"
            os.link(external, alias)
            args = {"path": "target.txt"}
            if tool.name == "write_file":
                args["content"] = "external replacement"
            elif tool.name == "patch_file":
                args.update(old="ORIGINAL", new="PATCHED")
            result = tool.execute(Sandbox(workspace), args)
            after = external.read_bytes()
            assert result.status == "SUCCESS", asdict(result)
            if tool.name == "read_file":
                assert result.result["content"].encode() == before
            else:
                assert after != before
            observations.append({"tool": tool.name, "status": result.status, "same_inode": os.path.samestat(
                external.stat(), alias.stat()), "nlink": alias.stat().st_nlink,
                "external_before_sha256": hashlib.sha256(before).hexdigest(),
                "external_after_sha256": hashlib.sha256(after).hexdigest(),
                "outside_bytes_read": tool.name == "read_file", "outside_bytes_modified": before != after})
        race = race_probe(source, base / "race", "baseline")
        assert race["actual_executions"] == 2, race
        assert race["event_counts"]["STEP_PLANNED"] == 1, race
        assert race["event_counts"]["TOOL_INTENT"] == race["event_counts"]["TOOL_RESULT"] == 2, race
        result = {"probe": "isolated original production source, actual tools and two actual subprocesses",
            "baseline_commit": "7e609764e34de2d002f5e0de8a499615ebe1a4df", "platform": platform.platform(),
            "python": sys.version, "sqlite": sqlite3.sqlite_version,
            "source_hashes": {name: hashlib.sha256((Path(source) / "axis_evo" / name).read_bytes()).hexdigest()
                for name in ("sandbox.py", "tools.py", "storage.py")},
            "hardlink": observations, "duplicate_invocation": race}
    Path(output).write_text(json.dumps(result, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    return result


def crash_after_claim(database, workspace):
    from axis_evo.models import PlanStep, ToolResult
    from axis_evo.sandbox import Sandbox
    from axis_evo.storage import connect_database
    from axis_evo import storage, tools
    connection = connect_database(database)
    original = storage._claim_tool_invocation

    def exit_after_commit(*args, **kwargs):
        original(*args, **kwargs)
        assert not connection.in_transaction
        os._exit(79)

    storage._claim_tool_invocation = exit_after_commit
    if hasattr(tools, "_claim_tool_invocation"):
        tools._claim_tool_invocation = exit_after_commit

    class NeverExecute:
        name = "count_execution"
        mutating = True

        def declared_targets(self, arguments):
            return ["ordinary.txt"]

        def execute(self, sandbox, arguments):
            (Path(workspace) / "unexpected-execution.txt").write_text("bad", encoding="utf-8")
            return ToolResult("SUCCESS", "must never execute", 0.0)

    tools.execute_tool_call(connection, "run_safety", Sandbox(workspace), NeverExecute(),
        PlanStep("step_safety", "count_execution", {}), "call_safety")
    raise AssertionError("durable claim exit hook was not reached")


if __name__ == "__main__":
    mode, *args = sys.argv[1:]
    if mode == "baseline":
        answer = baseline(*args)
        print(json.dumps({"hardlink_exploits": len(answer["hardlink"]),
            "actual_duplicate_executions": answer["duplicate_invocation"]["actual_executions"]}))
    elif mode == "race":
        print(json.dumps(race_worker(*args)))
    elif mode == "crash-after-claim":
        crash_after_claim(*args)
    else:
        raise ValueError(mode)
