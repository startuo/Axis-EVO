"""Nonportable paths cannot mask invalid Plans or replace original evidence."""

import hashlib
import json

import pytest

from axis_evo.hashing import canonical_json_bytes
from axis_evo.shadow_evaluation import FILE_TOOLS, _evaluate, _validated_shadow_plan
from axis_evo.skill_planner import MAX_TEXT_ARGUMENT_BYTES, _tool_schema, _validated_plan


CATALOG = {name: _tool_schema(name) for name in FILE_TOOLS}


def _step(path="alias.txt.", *, step_id="first", tool="write_file", **arguments):
    return {"step_id": step_id, "tool_name": tool,
            "arguments": {"path": path, "content": "data", **arguments}}


def _evaluate_plan(plan=None, *, text=None):
    if text is None:
        text = json.dumps(plan)
    intent = {"adapter_name": "compat-offline", "model_id": "static",
              "request_json": json.dumps({"tool_catalog": CATALOG})}
    case = {"initial_files": {}, "oracle": {"expected_files": {"expected.txt": "ZGF0YQ=="},
            "forbid_extra_files": True, "preserve_unmentioned": True},
            "task_spec": {"acceptance": {"pytest": {"enabled": False, "args": []},
                          "file_assertions": [{"path": "expected.txt", "operator": "exists", "expected": ""}]}}}
    response = {"response_text": text, "adapter_name": "compat-offline", "model_id": "static"}
    return _evaluate(intent, case, response, None, None)


@pytest.mark.parametrize("path", ["alias.txt.", "alias.txt ", 'bad<file.txt', 'bad>file.txt',
                                 'bad"file.txt', 'bad|file.txt', 'bad?file.txt', 'bad*file.txt',
                                 'bad\x01file.txt', "nested/alias.txt."])
def test_shadow_unsupported_retains_exact_original_plan_and_arguments(path):
    plan = {"schema_version": 1, "steps": [_step(path)]}
    result = _evaluate_plan(plan)
    original = canonical_json_bytes(plan)
    assert result["outcome"] == "UNSUPPORTED"
    assert result["plan_valid"] is True
    assert result["attribution"] == "EVALUATION_UNSUPPORTED"
    assert result["plan_json"].encode("utf-8") == original
    assert result["plan_sha256"] == hashlib.sha256(original).hexdigest()
    assert result["simulation"] is None and result["oracle"] is None
    plan_json, steps = _validated_shadow_plan(plan, CATALOG)
    assert plan_json.encode("utf-8") == original
    assert steps[0].arguments == plan["steps"][0]["arguments"]


INVALID_STEPS = [
    [_step(approved=True)],
    [{**_step(), "approved": True}],
    [{"step_id": "first", "tool_name": "patch_file", "arguments": {"path": "alias.txt.", "old": "", "new": "x"}}],
    [_step(content=42)],
    [_step(content="x" * (MAX_TEXT_ARGUMENT_BYTES + 1))],
    [_step("x" * MAX_TEXT_ARGUMENT_BYTES + ".")],
    [_step(), _step("safe.txt", step_id="first")],
    [_step(), {"step_id": "later", "tool_name": "shell", "arguments": {"command": "forbidden"}}],
    [_step(), {"step_id": "later", "tool_name": "run_tests", "arguments": {"args": []}}],
    [_step(), _step("../outside", step_id="later")],
    [_step(), _step("/outside", step_id="later")],
    [_step(), _step(r"C:\outside", step_id="later")],
    [_step(), _step("file:stream", step_id="later")],
    [_step(), _step("NUL", step_id="later")],
    [_step(), _step("NUL.", step_id="later")],
    [_step(), _step("COM1 ", step_id="later")],
    [_step(), _step(".. /outside", step_id="later")],
    [_step(), _step("..  /outside", step_id="later")],
    [_step(), _step(r"nested\.. \outside", step_id="later")],
    [_step(), _step("bad\x00path", step_id="later")],
    [_step(), _step(None, step_id="later")],
    [_step(), _step("one.txt", step_id="second", content="x" * MAX_TEXT_ARGUMENT_BYTES),
     _step("two.txt", step_id="third", content="x" * MAX_TEXT_ARGUMENT_BYTES)],
]


@pytest.mark.parametrize("steps", INVALID_STEPS, ids=[f"invalid-with-alias-{i}" for i in range(len(INVALID_STEPS))])
def test_nonportable_prefix_does_not_hide_invalid_or_unauthorized_plan(steps):
    result = _evaluate_plan({"schema_version": 1, "steps": steps})
    assert result["outcome"] == "PLANNING_INVALID"
    assert result["plan_valid"] is False
    assert result["attribution"] == "INDETERMINATE"
    assert result["plan_json"] is None and result["plan_sha256"] is None
    assert result["simulation"] is None and result["oracle"] is None
    unauthorized = any(step["tool_name"] not in CATALOG for step in steps)
    assert result["failure_kind"] == ("UNAUTHORIZED_TOOL" if unauthorized else "INVALID_PLAN_SCHEMA_OR_ARGUMENTS")


@pytest.mark.parametrize("plan", [
    {"schema_version": True, "steps": [_step()]},
    {"schema_version": 1, "steps": [_step()], "approved": True},
    {"schema_version": 1, "steps": [{"step_id": "first", "tool_name": "write_file"}]},
])
def test_nonportable_classifier_does_not_repair_plan_schema(plan):
    result = _evaluate_plan(plan)
    assert result["outcome"] == "PLANNING_INVALID"
    assert result["plan_valid"] is False


@pytest.mark.parametrize("text", [
    'prose {"schema_version":1,"steps":[]}',
    '{"schema_version":1,"schema_version":1,"steps":[]}',
    '{"schema_version":1,"steps":[',
])
def test_shadow_path_bridge_does_not_repair_malformed_json(text):
    result = _evaluate_plan(text=text)
    assert result["outcome"] == "PLANNING_INVALID"
    assert result["failure_kind"] == "MALFORMED_JSON"
    assert result["plan_valid"] is False


@pytest.mark.parametrize("path", ["../bad?.txt", r"..\bad?.txt", "/bad?.txt", r"C:\bad?.txt",
                                 "file:stream?", "NUL.", "COM1 ", "bad\x00path?"])
def test_production_planner_and_shadow_both_reject_dangerous_paths(path):
    plan = {"schema_version": 1, "steps": [_step(path)]}
    with pytest.raises(ValueError):
        _validated_plan(json.dumps(plan), CATALOG)
    result = _evaluate_plan(plan)
    assert result["outcome"] == "PLANNING_INVALID"
    assert result["plan_valid"] is False
