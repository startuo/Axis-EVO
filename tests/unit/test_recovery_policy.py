"""Deterministic file effects must match frozen tools, without executing them."""

import hashlib
import json

import pytest

from axis_evo.hashing import canonical_json_bytes
from axis_evo.recovery_policy import simulate_step, validate_operations


def snapshot(files, directories=()):
    entries = [{"path": path, "type": "directory"} for path in directories]
    entries.extend({"path": path, "type": "file", "size_bytes": len(data),
                    "sha256": hashlib.sha256(data).hexdigest()}
                   for path, data in files.items())
    entries.sort(key=lambda entry: tuple(entry["path"].split("/")))
    return canonical_json_bytes({"schema_version": 1, "entries": entries}).decode(), dict(files)


def step(tool, **arguments):
    return {"step_id": "remaining", "tool_name": tool, "arguments": arguments}


def task():
    return {"schema_version": 1, "task_id": "policy", "title": "Policy", "goal": "Controlled files",
            "workspace": {"seed_dir": "seed"}, "acceptance": {
                "pytest": {"enabled": False, "args": []}, "file_assertions": []}}


def test_write_effect_hashes_exact_utf8_bytes_without_normalizing_line_endings():
    old, files = snapshot({"config.txt": b"old\r\n"})
    text, after = simulate_step(step("write_file", path="config.txt", content="新值\r\n"), old, files)
    assert after == {"config.txt": "新值\r\n".encode("utf-8")}
    entry = json.loads(text)["entries"][0]
    assert entry["size_bytes"] == len(after["config.txt"])
    assert entry["sha256"] == hashlib.sha256(after["config.txt"]).hexdigest()
    assert files == {"config.txt": b"old\r\n"}


def test_write_effect_preserves_unrelated_files_and_empty_directories():
    before = {"config.txt": b"10", "other.txt": b"untouched"}
    manifest, artifacts = snapshot(before, ("empty",))
    text, after = simulate_step(step("write_file", path="config.txt", content="20"), manifest, artifacts)
    assert after == {"config.txt": b"20", "other.txt": b"untouched"}
    assert {"path": "empty", "type": "directory"} in json.loads(text)["entries"]
    assert artifacts == before


def test_patch_effect_uses_exact_before_bytes_and_one_replacement():
    manifest, artifacts = snapshot({"config.txt": "timeout=10\r\n备注\r\n".encode("utf-8")})
    text, after = simulate_step(step("patch_file", path="config.txt", old="timeout=10", new="timeout=20"),
                                manifest, artifacts)
    assert after["config.txt"] == "timeout=20\r\n备注\r\n".encode("utf-8")
    assert json.loads(text)["entries"][0]["sha256"] == hashlib.sha256(after["config.txt"]).hexdigest()


@pytest.mark.parametrize("before,old", [(b"aaa", "aa"), (b"aa aa", "aa"), (b"missing", "aa")])
def test_patch_rejects_nonunique_including_overlapping_matches(before, old):
    manifest, artifacts = snapshot({"config.txt": before})
    with pytest.raises(ValueError):
        simulate_step(step("patch_file", path="config.txt", old=old, new="changed"), manifest, artifacts)
    assert artifacts == {"config.txt": before}


def test_patch_rejects_non_utf8_before_state():
    manifest, artifacts = snapshot({"config.txt": b"\xff10"})
    with pytest.raises((ValueError, UnicodeError)):
        simulate_step(step("patch_file", path="config.txt", old="10", new="20"), manifest, artifacts)


def test_read_effect_preserves_the_complete_snapshot():
    manifest, artifacts = snapshot({"config.txt": b"10"})
    text, after = simulate_step(step("read_file", path="config.txt"), manifest, artifacts)
    assert text == manifest and after == artifacts


@pytest.mark.parametrize("path", ["../escape", "..\\escape", "/absolute", "C:\\host", "\\\\server\\share", "file:stream", "NUL"])
def test_operations_reject_workspace_escape_forms(path):
    with pytest.raises(ValueError):
        validate_operations([step("write_file", path=path, content="effect")], task())


@pytest.mark.parametrize("name,arguments", [
    ("run_tests", {"args": []}), ("send_payment", {"path": "payment"}),
    ("write_file", {"path": "config.txt", "content": "x", "unexpected": True}),
    ("write_file", {"path": "config.txt", "content": 1}),
    ("patch_file", {"path": "config.txt", "old": "", "new": "x"}),
    ("read_file", {"path": "config.txt", "content": "x"}),
])
def test_policy_rejects_unsupported_tools_or_nonexact_arguments(name, arguments):
    with pytest.raises(ValueError):
        validate_operations([{"step_id": "remaining", "tool_name": name, "arguments": arguments}], task())


def test_valid_file_suffix_passes_without_tool_execution():
    operations = [step("read_file", path="config.txt"),
                  {"step_id": "finish", "tool_name": "write_file", "arguments": {"path": "done.txt", "content": "done"}}]
    validate_operations(operations, task())


def test_manifest_and_artifact_disagreement_is_not_normalized():
    manifest, artifacts = snapshot({"config.txt": b"10"})
    artifacts["config.txt"] = b"changed"
    with pytest.raises(ValueError):
        simulate_step(step("write_file", path="config.txt", content="20"), manifest, artifacts)
