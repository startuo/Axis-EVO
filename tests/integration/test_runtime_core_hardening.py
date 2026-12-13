"""Security regressions use real filesystem and real pytest subprocesses."""
import json
import os
from pathlib import Path
import subprocess

import pytest

from axis_evo.models import PlanStep
from axis_evo.plugins import PluginRegistry
from axis_evo.runner import run_task
from axis_evo.sandbox import Sandbox
from axis_evo.tools import RunTestsTool, WriteFileTool
from axis_evo.validators import _run_pytest
from axis_evo import seed_copy
from axis_evo.process_limits import bounded_run, child_environment, OutputLimitExceeded
import sys


@pytest.mark.skipif(os.name != "nt", reason="actual Windows junction requires Windows")
@pytest.mark.parametrize("position", ["external", "nested", "root", "parent"])
def test_seed_junction_is_rejected_before_copy(tmp_path, position):
    outside = tmp_path / "outside"
    outside.mkdir()
    (outside / "secret.txt").write_bytes(b"outside-sentinel")
    seed = tmp_path / "seed"
    seed.mkdir()
    link = seed / "redirect"
    if position == "nested":
        (seed / "nested").mkdir()
        link = seed / "nested" / "redirect"
    if position in {"root", "parent"}:
        link = tmp_path / "redirect"
    created = subprocess.run(["cmd", "/c", "mklink", "/J", str(link), str(outside)], capture_output=True)
    assert created.returncode == 0, created.stderr
    try:
        source = link if position == "root" else link / "child" if position == "parent" else seed
        if position == "parent":
            (outside / "child").mkdir()
        with pytest.raises(ValueError):
            Sandbox.from_seed(source, tmp_path / "workspace")
        assert not (tmp_path / "workspace").exists()
        assert (outside / "secret.txt").read_bytes() == b"outside-sentinel"
    finally:
        link.rmdir()


def test_seed_hard_link_is_rejected_without_partial_workspace(tmp_path):
    seed = tmp_path / "seed"
    seed.mkdir()
    outside = tmp_path / "outside.txt"
    outside.write_bytes(b"private")
    os.link(outside, seed / "linked.txt")
    with pytest.raises(ValueError):
        Sandbox.from_seed(seed, tmp_path / "workspace")
    assert not (tmp_path / "workspace").exists()
    assert outside.read_bytes() == b"private"


@pytest.mark.parametrize("boundary", ["tool", "acceptance"])
def test_pytest_child_does_not_inherit_backend_credentials(tmp_path, monkeypatch, boundary):
    sandbox = Sandbox(tmp_path)
    monkeypatch.setenv("DEEPSEEK_API_KEY", "synthetic-private-sentinel")
    monkeypatch.setenv("AXIS_EVO_SESSION_SECRET", "synthetic-session-sentinel")
    (tmp_path / "test_env.py").write_text(
        "import os\ndef test_env():\n"
        "    assert 'DEEPSEEK_API_KEY' not in os.environ\n"
        "    assert 'AXIS_EVO_SESSION_SECRET' not in os.environ\n", encoding="utf-8")
    result = RunTestsTool().execute(sandbox, {"args": ["-q", "test_env.py"]}) if boundary == "tool" else _run_pytest(sandbox, ["-q", "test_env.py"])
    assert result.status == "SUCCESS" if boundary == "tool" else result["passed"]


@pytest.mark.skipif(os.name != 'nt', reason='Windows interpreter path metadata')
def test_child_system_drive_is_derived_from_valid_system_root(tmp_path, monkeypatch):
    monkeypatch.setenv('SYSTEMDRIVE', 'untrusted-injected-value')
    environment = child_environment()
    assert environment['SYSTEMDRIVE'] == os.path.splitdrive(environment['SYSTEMROOT'])[0]
    assert environment['SYSTEMDRIVE'] != 'untrusted-injected-value'
    sandbox = Sandbox(tmp_path)
    (tmp_path / 'test_os_path.py').write_text('def test_ok():\n    assert True\n', encoding='utf-8')
    result = RunTestsTool().execute(sandbox, {'args': ['-q', 'test_os_path.py']})
    assert result.status == 'SUCCESS'
    assert not (tmp_path / '%SystemDrive%').exists()


@pytest.mark.parametrize("boundary", ["tool", "acceptance"])
def test_pytest_output_flood_fails_with_bounded_capture(tmp_path, boundary):
    sandbox = Sandbox(tmp_path)
    (tmp_path / "test_flood.py").write_text("def test_flood():\n    print('x' * (2 * 1024 * 1024))\n    assert False\n", encoding="utf-8")
    result = RunTestsTool().execute(sandbox, {"args": ["-q", "test_flood.py"]}) if boundary == "tool" else _run_pytest(sandbox, ["-q", "test_flood.py"])
    detail = result.result if boundary == "tool" else result
    assert detail.get("reason") == "OUTPUT_LIMIT_EXCEEDED"
    assert len(detail["stdout"].encode("utf-8")) <= 65536
    assert len(detail["stderr"].encode("utf-8")) <= 65536
    assert result.status == "FAILED" if boundary == "tool" else not result["passed"]


def test_predictable_path_rejection_has_terminal_explanation(database, tmp_path):
    seed = tmp_path / "seed"
    seed.mkdir()
    task = {"schema_version": 1, "task_id": "reject", "title": "Reject", "goal": "Reject",
            "workspace": {"seed_dir": "seed"}, "acceptance": {"pytest": {"enabled": False, "args": []},
            "file_assertions": [{"path": "safe.txt", "operator": "exists", "expected": ""}]}}
    path = tmp_path / "task.json"
    path.write_text(json.dumps(task), encoding="utf-8")
    tools = PluginRegistry()
    tools.register(WriteFileTool())
    with pytest.raises(ValueError):
        run_task(database, path, tmp_path / "workspace", [PlanStep("reject", "write_file", {"path": "../outside.txt", "content": "bad"})], tools)
    assert database.execute("SELECT count(*) FROM runs").fetchone()[0] == 0
    assert database.execute("SELECT count(*) FROM events").fetchone()[0] == 0
    assert not (tmp_path / "workspace").exists()
    assert not (tmp_path / "outside.txt").exists()


@pytest.mark.skipif(os.name != 'nt', reason='actual Windows junction replacement')
def test_destination_root_replacement_does_not_write_outside(tmp_path, monkeypatch):
    seed, outside, workspace = tmp_path / 'seed', tmp_path / 'outside', tmp_path / 'workspace'
    (seed / 'nested').mkdir(parents=True)
    outside.mkdir()
    (outside / 'secret.txt').write_bytes(b'outside')
    (seed / 'nested/payload.txt').write_bytes(b'payload')
    original = Path.mkdir
    def replaced(path, *args, **kwargs):
        result = original(path, *args, **kwargs)
        if path == workspace:
            path.rename(tmp_path / 'displaced')
            created = subprocess.run(['cmd', '/c', 'mklink', '/J', str(path), str(outside)], capture_output=True)
            assert created.returncode == 0
        return result
    monkeypatch.setattr(Path, 'mkdir', replaced)
    try:
        with pytest.raises(ValueError):
            Sandbox.from_seed(seed, workspace)
        assert not (outside / 'nested').exists()
        assert (outside / 'secret.txt').read_bytes() == b'outside'
    finally:
        if workspace.exists():
            workspace.rmdir()


def test_copy_budget_and_copy_failure_clean_only_new_workspace(tmp_path, monkeypatch):
    seed = tmp_path / 'seed'
    seed.mkdir()
    (seed / 'one.txt').write_bytes(b'one')
    monkeypatch.setattr(seed_copy, 'MAX_SEED_FILES', 0)
    with pytest.raises(ValueError, match='budget'):
        Sandbox.from_seed(seed, tmp_path / 'workspace')
    assert not (tmp_path / 'workspace').exists()
    monkeypatch.setattr(seed_copy, 'MAX_SEED_FILES', 4096)
    from axis_evo.sandbox import _ContainedPath
    original = _ContainedPath.open
    def rejected(path, *args, **kwargs):
        if args and args[0] == 'xb':
            raise OSError('injected destination failure')
        return original(path, *args, **kwargs)
    monkeypatch.setattr(_ContainedPath, 'open', rejected)
    with pytest.raises(OSError, match='injected'):
        Sandbox.from_seed(seed, tmp_path / 'workspace')
    assert not (tmp_path / 'workspace').exists()
    assert (seed / 'one.txt').read_bytes() == b'one'


@pytest.mark.parametrize('fd', [1, 2])
def test_fast_raw_output_flood_is_stopped_while_produced(tmp_path, fd):
    command = [sys.executable, '-c', f"import os,time; os.write({fd},b'\\x00'*2097152); time.sleep(30)"]
    with pytest.raises(OutputLimitExceeded) as error:
        bounded_run(command, cwd=tmp_path, env=child_environment(), timeout=5)
    assert len(error.value.stdout.encode()) <= 4096 and len(error.value.stderr.encode()) <= 4096
    assert len(json.dumps({'stdout': error.value.stdout, 'stderr': error.value.stderr}).encode()) < 65536


def test_nonterminating_child_and_grandchild_are_stopped(tmp_path):
    marker = tmp_path / 'late-side-effect.txt'
    grandchild = "import time,pathlib; time.sleep(2); pathlib.Path(" + repr(str(marker)) + ").write_text('alive'); time.sleep(30)"
    parent = "import subprocess,sys; subprocess.Popen([sys.executable,'-c'," + repr(grandchild) + "])"
    with pytest.raises(subprocess.TimeoutExpired):
        bounded_run([sys.executable, '-c', parent], cwd=tmp_path, env=child_environment(), timeout=0.5)
    import time
    time.sleep(2.1)
    assert not marker.exists()


def test_reader_start_failure_cannot_leave_a_child_alive(tmp_path, monkeypatch):
    from axis_evo import process_limits
    processes = []
    original = process_limits.managed_popen
    def spawned(*args, **kwargs):
        process = original(*args, **kwargs)
        processes.append(process)
        return process
    monkeypatch.setattr(process_limits, 'managed_popen', spawned)
    def cannot_start(self):
        raise RuntimeError('injected reader exhaustion')
    monkeypatch.setattr(process_limits.threading.Thread, 'start', cannot_start)
    with pytest.raises(RuntimeError, match='reader exhaustion'):
        bounded_run([sys.executable, '-c', 'import time; time.sleep(30)'], cwd=tmp_path, env=child_environment())
    assert len(processes) == 1 and processes[0].poll() is not None
    if os.name == 'nt':
        assert processes[0]._axis_job.handle is None


@pytest.mark.skipif(os.name != 'nt', reason='Windows inode-verified delete handles')
@pytest.mark.parametrize('replace_root', [False, True])
def test_partial_copy_cleanup_preserves_replaced_outside_tree(tmp_path, monkeypatch, replace_root):
    seed, root, outside = tmp_path / 'seed', tmp_path / 'workspace', tmp_path / 'outside'
    seed.mkdir()
    outside.mkdir()
    (outside / 'important.txt').write_bytes(b'keep-external-bytes')
    (seed / 'first.txt').write_bytes(b'first')
    (seed / 'second.txt').write_bytes(b'second')
    from axis_evo.sandbox import _ContainedPath
    original_open = _ContainedPath.open
    writes = []
    def fail_second(path, *args, **kwargs):
        if args and args[0] == 'xb':
            writes.append(path)
            if len(writes) == 2:
                raise OSError('second copy failed')
        return original_open(path, *args, **kwargs)
    monkeypatch.setattr(_ContainedPath, 'open', fail_second)
    original_cleanup = seed_copy.cleanup_created_tree
    def replaced_cleanup(path, identity, files, directories):
        if replace_root:
            path.rename(tmp_path / 'owned-displaced')
            outside.rename(path)
        return original_cleanup(path, identity, files, directories)
    monkeypatch.setattr(seed_copy, 'cleanup_created_tree', replaced_cleanup)
    with pytest.raises(OSError, match='second copy'):
        Sandbox.from_seed(seed, root)
    if replace_root:
        assert (root / 'important.txt').read_bytes() == b'keep-external-bytes'
        assert (tmp_path / 'owned-displaced').exists()
    else:
        assert not root.exists()
        assert (outside / 'important.txt').read_bytes() == b'keep-external-bytes'
