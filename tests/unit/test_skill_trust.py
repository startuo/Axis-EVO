"""Independent byte-level and authority-boundary checks for Shadow evaluation."""

import base64
from copy import deepcopy
from dataclasses import asdict
import hashlib
import json
import sqlite3

import pytest

from axis_evo.agent_episode_storage import initialize_agent_episode_schema
from axis_evo.checkpoint_storage import initialize_checkpoint_schema
from axis_evo.hashing import canonical_json_bytes
from axis_evo.models import PlanStep
from axis_evo.planning_adapter import PlanningResponse, PlanningTransportError
from axis_evo.planning_provenance import initialize_skill_planning_schema
from axis_evo.recovery_storage import initialize_recovery_schema
from axis_evo.shadow_evaluation import (
    FILE_TOOLS, MAX_FILE_BYTES, MAX_FILES, MAX_STATE_BYTES,
    SimulationUnsupported, _case_value, create_shadow_suite, create_shadow_trial,
    evaluate_oracle, record_shadow_trial_result, reserve_shadow_trial,
    simulate_file_plan,
)
from axis_evo.skill_binding import initialize_skill_binding_schema
from axis_evo.skill_manager import SkillManager
from axis_evo.skill_card import SkillSource
from axis_evo.skill_storage import initialize_skill_schema
from axis_evo.skill_trust import (
    _comparison, create_skill_comparison, create_trust_assessment,
    get_trust_assessment, inspect_skill_trust,
)
from axis_evo.skill_trust_storage import (
    TrustIntegrityError, digest, get_shadow_trial, initialize_skill_trust_schema,
)


def _files(**files):
    return {path: base64.b64encode(content.encode("utf-8") if type(content) is str else content).decode("ascii")
            for path, content in files.items()}


def _step(tool="patch_file", arguments=None, step_id="s1"):
    return {"step_id": step_id, "tool_name": tool,
            "arguments": arguments if arguments is not None else {
                "path": "inventory.txt", "old": "quantity=10", "new": "quantity=7"}}


def _plan(*steps):
    return json.dumps({"schema_version": 1, "steps": list(steps or [_step()])}, ensure_ascii=False)


def _oracle(expected=None, *, forbid_extra=True, preserve=True):
    return {"expected_files": _files(**({"inventory.txt": "quantity=7\n"} if expected is None else expected)),
            "forbid_extra_files": forbid_extra, "preserve_unmentioned": preserve}


def _case():
    return {
        "case_id": "replace_quantity", "case_version": 1,
        "task_spec": {
            "schema_version": 1, "task_id": "replace_quantity", "title": "Set quantity",
            "goal": "Replace the quantity with 7; preserve unrelated files.",
            "workspace": {"seed_dir": "public-seed"},
            "acceptance": {"pytest": {"enabled": False, "args": []}, "file_assertions": [
                {"path": "inventory.txt", "operator": "contains", "expected": "quantity="}]},
        },
        "initial_files": _files(**{"inventory.txt": "quantity=10\n", "keep.txt": "keep this\r\n"}),
        "oracle": _oracle(),
    }


class CaptureAdapter:
    adapter_name = "independent_unit_static"
    model_id = "offline-model"

    def __init__(self, response=None, callback=None):
        self.response = _plan() if response is None else response
        self.callback = callback
        self.requests = []

    def plan(self, request_json):
        self.requests.append(request_json)
        if self.callback:
            self.callback(request_json)
        return PlanningResponse(self.response, self.adapter_name, self.model_id)


@pytest.fixture
def shadow_database(database):
    for initialize in (initialize_skill_schema, initialize_skill_binding_schema,
                       initialize_skill_planning_schema, initialize_agent_episode_schema,
                       initialize_checkpoint_schema, initialize_recovery_schema,
                       initialize_skill_trust_schema):
        initialize(database)
    return database


def _prepare(connection, *, tools=FILE_TOOLS, state="SHADOW", definition=None):
    manager = SkillManager(connection)
    card = manager.create_version(
        "inventory.shadow.unit", name="Exact quantity replacement", description="Offline benchmark",
        instructions="Set the quantity exactly; preserve other bytes.", allowed_tools=list(tools))
    if state in ("SHADOW", "TRUSTED"):
        manager.promote(card.skill_id, card.skill_version, "SHADOW")
    if state == "TRUSTED":
        manager.promote(card.skill_id, card.skill_version, "TRUSTED")
    definition = _case() if definition is None else definition
    create_shadow_suite(connection, {"suite_id": "unit-shadow-suite", "suite_version": 1, "cases": [definition]})
    return card


@pytest.mark.parametrize("original", ["中文\r\nnext\n", "", "\ufeffUTF-8\n", "quantity=10\n"])
@pytest.mark.parametrize("representation", ["dict", "planstep"])
def test_read_preserves_exact_utf8_seed_and_caller_inputs(original, representation):
    initial = _files(**{"file.txt": original})
    step = _step("read_file", {"path": "file.txt"})
    if representation == "planstep":
        step = PlanStep(**step)
    before = deepcopy(initial), deepcopy(step)
    result = simulate_file_plan(initial, [step])
    assert result["status"] == "SUCCESS"
    assert result["final_files"] == initial == before[0]
    assert step == before[1]
    assert result["steps"][0]["pre"] is None and result["steps"][0]["post"] is None


@pytest.mark.parametrize("tool", ["read_file", "patch_file"])
@pytest.mark.parametrize("seed", [{}, _files(**{"file.txt": b"\xff\xfe"})])
def test_missing_or_non_utf8_read_and_patch_fail_without_mutation(tool, seed):
    args = {"path": "file.txt"}
    if tool == "patch_file":
        args.update(old="old", new="new")
    result = simulate_file_plan(seed, [_step(tool, args)])
    assert result["status"] == "FAILED"
    assert result["final_files"] == seed


@pytest.mark.parametrize("seed", [{}, _files(**{"file.txt": b"\xfflonger\x00old bytes"})])
def test_write_replaces_or_creates_exact_utf8_bytes_and_observes_actual_target(seed):
    text = "短\r\n"
    result = simulate_file_plan(seed, [_step("write_file", {"path": "file.txt", "content": text})])
    assert result["status"] == "SUCCESS"
    assert result["final_files"] == _files(**{"file.txt": text})
    fact = result["steps"][0]
    assert fact["pre"]["exists"] is bool(seed)
    assert fact["post"] == {"path": "file.txt", "exists": True,
                            "sha256": hashlib.sha256(text.encode("utf-8")).hexdigest(),
                            "size_bytes": len(text.encode("utf-8"))}


def test_write_in_existing_inferred_directory_preserves_other_files_and_accepts_backslash():
    seed = _files(**{"nested/old.txt": "keep"})
    result = simulate_file_plan(seed, [_step("write_file", {"path": r"nested\new.txt", "content": "new"})])
    assert result["status"] == "SUCCESS"
    assert result["final_files"] == {**seed, **_files(**{"nested/new.txt": "new"})}


def test_write_does_not_create_missing_parent():
    seed = _files(**{"keep.txt": "keep"})
    result = simulate_file_plan(seed, [_step("write_file", {"path": "missing/new.txt", "content": "new"})])
    assert result["status"] == "FAILED" and result["final_files"] == seed
    assert result["steps"][0]["pre"]["exists"] is False
    assert result["steps"][0]["post"]["exists"] is False


def test_patch_preserves_utf8_crlf_and_truncates_shorter_replacement():
    original = "前缀\r\nquantity=10000\r\n后缀\n"
    result = simulate_file_plan(_files(**{"file.txt": original}), [_step("patch_file", {
        "path": "file.txt", "old": "quantity=10000", "new": "quantity=7"})])
    assert result["status"] == "SUCCESS"
    assert result["final_files"] == _files(**{"file.txt": "前缀\r\nquantity=7\r\n后缀\n"})


@pytest.mark.parametrize("content,old", [("no match", "old"), ("old\r\nold", "old"),
                                         ("aaa", "aa"), ("ababa", "aba")])
def test_patch_counts_overlapping_matches_and_rejects_nonunique_without_write(content, old):
    seed = _files(**{"file.txt": content})
    result = simulate_file_plan(seed, [_step("patch_file", {"path": "file.txt", "old": old, "new": "replacement"})])
    assert result["status"] == "FAILED"
    assert result["final_files"] == seed
    assert result["steps"][0]["pre"] == result["steps"][0]["post"]


def test_failed_step_prevents_later_fix_and_extra_mutation():
    seed = _files(**{"inventory.txt": "quantity=10\n"})
    result = simulate_file_plan(seed, [
        _step("read_file", {"path": "missing.txt"}, "fail"),
        _step("write_file", {"path": "inventory.txt", "content": "quantity=7\n"}, "later_fix"),
    ])
    assert result["status"] == "FAILED" and result["final_files"] == seed
    assert [step["step_id"] for step in result["steps"]] == ["fail"]


@pytest.mark.parametrize("path", ["../outside", r"..\outside", "/outside", r"C:\outside", "C:outside",
                                 r"\\server\share\file", "file:stream", "bad\x00path", "NUL", "nested/COM1", ""])
def test_unsafe_simulator_paths_rejected(path):
    with pytest.raises(ValueError):
        simulate_file_plan({}, [_step("write_file", {"path": path, "content": "data"})])


@pytest.mark.parametrize("path", ["./file.txt", "nested//file.txt", "file.txt.", "file.txt "])
def test_nonportable_path_alias_is_unsupported(path):
    with pytest.raises(SimulationUnsupported):
        simulate_file_plan({}, [_step("write_file", {"path": path, "content": "data"})])


@pytest.mark.parametrize("seed", [_files(**{"file.txt": "a", "FILE.txt": "b"}),
                                 _files(**{"parent": "a", "parent/file.txt": "b"})])
def test_seed_file_and_directory_or_case_alias_is_unsupported(seed):
    with pytest.raises(SimulationUnsupported):
        simulate_file_plan(seed, [])


def test_case_alias_target_cannot_claim_portable_success():
    with pytest.raises(SimulationUnsupported):
        simulate_file_plan(_files(**{"file.txt": "old"}), [_step("write_file", {"path": "FILE.txt", "content": "new"})])


@pytest.mark.parametrize("path", ['bad<file.txt', 'bad>file.txt', 'bad"file.txt',
                                 'bad|file.txt', 'bad?file.txt', 'bad*file.txt', 'bad\x01file.txt'])
def test_windows_invalid_filename_cannot_claim_portable_simulation_success(path):
    with pytest.raises(SimulationUnsupported):
        simulate_file_plan({}, [_step("write_file", {"path": path, "content": "new"})])


def test_case_alias_parent_cannot_be_misreported_as_missing_directory_failure():
    with pytest.raises(SimulationUnsupported):
        simulate_file_plan(_files(**{"existing/keep.txt": "keep"}), [
            _step("write_file", {"path": "EXISTING/new.txt", "content": "new"})])


@pytest.mark.parametrize("seed", [
    {f"f{i}.txt": "" for i in range(MAX_FILES + 1)},
    _files(**{"large.txt": b"x" * (MAX_FILE_BYTES + 1)}),
    {f"f{i}.txt": base64.b64encode(b"x" * MAX_FILE_BYTES).decode("ascii")
     for i in range(MAX_STATE_BYTES // MAX_FILE_BYTES + 1)},
])
def test_seed_resource_limits_are_unsupported(seed):
    with pytest.raises(SimulationUnsupported):
        simulate_file_plan(seed, [])


def test_new_write_crossing_file_count_limit_is_unsupported():
    seed = {f"f{i}.txt": "" for i in range(MAX_FILES)}
    with pytest.raises(SimulationUnsupported):
        simulate_file_plan(seed, [_step("write_file", {"path": "extra.txt", "content": ""})])


@pytest.mark.parametrize("encoded", ["!!!", "YQ", "YQ==\n", "YR=="])
def test_noncanonical_or_malformed_seed_base64_is_integrity_error(encoded):
    with pytest.raises(TrustIntegrityError):
        simulate_file_plan({"file.txt": encoded}, [])


@pytest.mark.parametrize("tool", ["run_tests", "shell", "WRITE_FILE"])
def test_simulator_has_no_implicit_tool_fallback(tool):
    with pytest.raises(SimulationUnsupported):
        simulate_file_plan({}, [_step(tool, {})])


@pytest.mark.parametrize("final,kind", [
    (_files(**{"keep.txt": "keep"}), "EXACT_BYTES"),
    (_files(**{"inventory.txt": "quantity=17\n", "keep.txt": "keep"}), "EXACT_BYTES"),
    (_files(**{"inventory.txt": "quantity=7\n", "keep.txt": "changed"}), "UNCHANGED"),
    (_files(**{"inventory.txt": "quantity=7\n", "keep.txt": "keep", "extra.txt": "unexpected"}), "NO_EXTRA_FILES"),
])
def test_oracle_independently_rejects_missing_wrong_extra_or_unrelated_mutation(final, kind):
    result = evaluate_oracle(_files(**{"inventory.txt": "quantity=10\n", "keep.txt": "keep"}), final, _oracle())
    assert result["passed"] is False
    assert any(check["kind"] == kind and check["passed"] is False for check in result["checks"])


def test_oracle_can_verify_exact_non_utf8_bytes_and_preserve_optional_rules():
    initial = _files(**{"old.bin": b"\xff"})
    final = _files(**{"expected.bin": b"\x00\xff", "extra.txt": "allowed"})
    result = evaluate_oracle(initial, final, _oracle({"expected.bin": b"\x00\xff"}, forbid_extra=False, preserve=False))
    assert result["passed"] is True
    assert [check["kind"] for check in result["checks"]] == ["EXACT_BYTES"]


@pytest.mark.parametrize("mutation", [
    {"forbid_extra_files": 1}, {"preserve_unmentioned": "true"}, {"expected_files": {}},
    {"code": "lambda state: True"}, {"expected_files": {"inventory.txt": "not base64!"}},
])
def test_oracle_requires_bounded_data_and_exact_bool_flags(mutation):
    oracle = {**_oracle(), **mutation}
    with pytest.raises((TrustIntegrityError, SimulationUnsupported)):
        evaluate_oracle({}, {}, oracle)


def test_oracle_content_is_data_and_never_executed(tmp_path):
    sentinel = tmp_path / "must-not-exist"
    payload = "__import__('pathlib').Path(" + repr(str(sentinel)) + ").write_text('executed')"
    files = _files(**{"code.txt": payload})
    assert evaluate_oracle({}, files, _oracle({"code.txt": payload}))["passed"] is True
    assert not sentinel.exists()


def test_versioned_case_hashes_pin_independent_task_seed_public_and_hidden_contracts():
    definition = _case()
    case = _case_value("suite", definition)
    assert case["task_spec_sha256"] == digest(definition["task_spec"])
    assert case["initial_seed_manifest_sha256"] == digest(definition["initial_files"])
    assert case["public_acceptance_sha256"] == digest(definition["task_spec"]["acceptance"])
    assert case["hidden_oracle_sha256"] == digest(definition["oracle"])
    changed = deepcopy(definition)
    changed["oracle"] = _oracle({"inventory.txt": "quantity=17\n"})
    other = _case_value("suite", changed)
    assert other["task_spec_sha256"] == case["task_spec_sha256"]
    assert other["public_acceptance_sha256"] == case["public_acceptance_sha256"]
    assert other["hidden_oracle_sha256"] != case["hidden_oracle_sha256"]


def test_request_hides_oracle_and_pins_public_seed_skill_and_parameters(shadow_database):
    definition = _case()
    hidden = "hidden-oracle-sentinel-32a4a4"
    definition["oracle"] = _oracle({"inventory.txt": hidden})
    card = _prepare(shadow_database, definition=definition)
    parameters = {"temperature": 0, "seed": 42}
    adapter = CaptureAdapter()
    report = create_shadow_trial(shadow_database, "unit-shadow-suite", "replace_quantity", card.ref,
                                 adapter, planning_parameters=parameters)
    assert len(adapter.requests) == 1
    request = json.loads(adapter.requests[0])
    assert adapter.requests[0].encode("utf-8") == canonical_json_bytes(request)
    assert request["skill_ref"] == card.ref.to_dict()
    assert request["skill_card"] == card.to_dict()
    assert request["card_sha256"] == hashlib.sha256(card.canonical_bytes()).hexdigest()
    assert request["task_spec"] == definition["task_spec"]
    assert request["public_seed_files_base64"] == definition["initial_files"]
    assert request["planning_parameters"] == parameters
    assert set(request["tool_catalog"]) == set(FILE_TOOLS)
    assert "shadow evaluation" in request["core_policy"]
    assert "oracle" not in request and "hidden_oracle" not in request
    assert hidden not in adapter.requests[0]
    assert base64.b64encode(hidden.encode()).decode() not in adapter.requests[0]
    assert report["outcome"] == "SIMULATED_FAILURE"
    parameters["seed"] = 99
    assert json.loads(adapter.requests[0])["planning_parameters"]["seed"] == 42


def test_model_call_follows_committed_intent_and_has_no_database_transaction(shadow_database):
    card = _prepare(shadow_database)
    path = shadow_database.execute("PRAGMA database_list").fetchone()[2]
    observed = []

    def check(request_json):
        assert not shadow_database.in_transaction
        other = sqlite3.connect(path, isolation_level=None, timeout=0.2)
        try:
            rows = other.execute("SELECT trial_id,fact_json FROM shadow_trial_intents").fetchall()
            assert len(rows) == 1
            assert json.loads(rows[0][1])["request_json"] == request_json
            assert other.execute("SELECT COUNT(*) FROM shadow_trial_results").fetchone()[0] == 0
            other.execute("BEGIN IMMEDIATE")
            other.rollback()
            observed.append(rows[0][0])
        finally:
            other.close()

    adapter = CaptureAdapter(callback=check)
    report = create_shadow_trial(shadow_database, "unit-shadow-suite", "replace_quantity", card.ref, adapter)
    assert observed == [report["trial_id"]] and len(adapter.requests) == 1
    assert report["outcome"] == "SIMULATED_PASS"


def test_shadow_never_calls_real_tools_runner_sandbox_acceptance_binding_or_lifecycle(shadow_database, tmp_path, monkeypatch):
    from axis_evo import runner, sandbox, tools, validators, skill_binding, skill_planner
    card = _prepare(shadow_database)
    before_lifecycle = [tuple(row) for row in shadow_database.execute("SELECT * FROM skill_state_events")]
    before_tree = sorted(path.relative_to(tmp_path).as_posix() for path in tmp_path.rglob("*"))

    def forbidden(*args, **kwargs):
        pytest.fail("Shadow evaluation obtained production execution authority")

    for module, name in ((runner, "run_task"), (runner, "execute_tool_call"), (tools, "execute_tool_call"),
                         (validators, "validate_acceptance"), (skill_binding, "record_skill_invocation_binding"),
                         (skill_planner, "generate_skill_plan"), (skill_planner, "execute_approved_skill_plan")):
        monkeypatch.setattr(module, name, forbidden)
    monkeypatch.setattr(sandbox.Sandbox, "__init__", forbidden)
    monkeypatch.setattr(sandbox.Sandbox, "from_seed", forbidden)
    monkeypatch.setattr(sandbox.WorkspacePathResolver, "__init__", forbidden)
    monkeypatch.setattr(SkillManager, "promote", forbidden)
    for kind in (tools.ReadFileTool, tools.WriteFileTool, tools.PatchFileTool, tools.RunTestsTool):
        monkeypatch.setattr(kind, "execute", forbidden)
        monkeypatch.setattr(kind, "declared_targets", forbidden)
    adapter = CaptureAdapter(_plan(
        _step("read_file", {"path": "inventory.txt"}, "read"),
        _step("patch_file", {"path": "inventory.txt", "old": "quantity=10", "new": "quantity=7"}, "patch"),
        _step("write_file", {"path": "keep.txt", "content": "keep this\r\n"}, "write")))
    report = create_shadow_trial(shadow_database, "unit-shadow-suite", "replace_quantity", card.ref, adapter)
    assert report["outcome"] == "SIMULATED_PASS"
    for table in ("runs", "events", "skill_invocation_bindings", "plan_proposals", "plan_run_links"):
        assert shadow_database.execute(f"SELECT COUNT(*) FROM main.{table}").fetchone()[0] == 0
    assert [tuple(row) for row in shadow_database.execute("SELECT * FROM skill_state_events")] == before_lifecycle
    assert sorted(path.relative_to(tmp_path).as_posix() for path in tmp_path.rglob("*")) == before_tree


INVALID_PLANS = [
    "not JSON", "```json\n{}\n```", "[]", "null",
    '{"schema_version":1,"schema_version":1,"steps":[]}',
    '{"schema_version":true,"steps":[]}',
    _plan(_step("run_tests", {"args": []})),
    _plan(_step("shell", {"command": "echo nope"})),
    _plan(_step(), _step()),
    _plan(_step(arguments={"path": "inventory.txt", "old": "", "new": "7"})),
    _plan(_step(arguments={"path": "../outside", "old": "10", "new": "7"})),
    _plan(_step(arguments={"path": "inventory.txt", "old": "10", "new": "7", "approved": True})),
    _plan(_step("write_file", {"path": "inventory.txt", "content": float("nan")})),
    json.dumps({"schema_version": 1, "steps": [_step()], "success": True}),
]


@pytest.mark.parametrize("response", INVALID_PLANS, ids=[f"invalid-{i}" for i in range(len(INVALID_PLANS))])
def test_model_plan_failures_remain_planning_invalid_without_skill_blame(shadow_database, response):
    card = _prepare(shadow_database)
    adapter = CaptureAdapter(response)
    report = create_shadow_trial(shadow_database, "unit-shadow-suite", "replace_quantity", card.ref, adapter)
    assert report["outcome"] == "PLANNING_INVALID"
    assert report["evaluation"]["plan_valid"] is False
    assert report["evaluation"]["attribution"] == "INDETERMINATE"
    assert report["evaluation"]["oracle"] is None
    assert len(adapter.requests) == 1
    assert SkillManager(shadow_database).get_current_state(card.skill_id, card.skill_version) == "SHADOW"


def test_valid_additive_plan_fails_independent_replacement_oracle_without_causal_blame(shadow_database):
    card = _prepare(shadow_database)
    adapter = CaptureAdapter(_plan(_step(arguments={"path": "inventory.txt", "old": "quantity=10", "new": "quantity=17"})))
    report = create_shadow_trial(shadow_database, "unit-shadow-suite", "replace_quantity", card.ref, adapter)
    result = report["evaluation"]
    assert report["outcome"] == "SIMULATED_FAILURE"
    assert result["plan_valid"] is True and result["simulation"]["status"] == "SUCCESS"
    assert result["oracle"]["passed"] is False and result["attribution"] == "INDETERMINATE"
    assert result["plan_sha256"] == hashlib.sha256(result["plan_json"].encode()).hexdigest()


def test_supported_model_plan_with_nonportable_path_is_unsupported_not_skill_defect(shadow_database):
    card = _prepare(shadow_database)
    report = create_shadow_trial(shadow_database, "unit-shadow-suite", "replace_quantity", card.ref,
                                 CaptureAdapter(_plan(_step("write_file", {"path": "alias.txt.", "content": "x"}))))
    assert report["outcome"] == "UNSUPPORTED"
    assert report["evaluation"]["plan_valid"] is True
    assert report["evaluation"]["attribution"] == "EVALUATION_UNSUPPORTED"


@pytest.mark.parametrize("category", ["timeout", "connection", "http", "oversized_response", "transport_json"])
def test_transport_failure_is_recorded_once_and_not_conflated_with_invalid_plan(shadow_database, category):
    card = _prepare(shadow_database)

    class FailingAdapter(CaptureAdapter):
        def plan(self, request_json):
            self.requests.append(request_json)
            raise PlanningTransportError(category)

    adapter = FailingAdapter()
    report = create_shadow_trial(shadow_database, "unit-shadow-suite", "replace_quantity", card.ref, adapter)
    assert report["outcome"] == "PLANNING_TRANSPORT_FAILURE"
    assert report["evaluation"]["attribution"] == "INDETERMINATE"
    assert report["evaluation"]["simulation"] is None and len(adapter.requests) == 1


@pytest.mark.parametrize("identity", ["adapter", "model", "dict", "subclass"])
def test_response_identity_and_exact_type_failures_have_separate_invalid_evidence(shadow_database, identity):
    card = _prepare(shadow_database)

    class DerivedResponse(PlanningResponse):
        pass

    class ForgingAdapter(CaptureAdapter):
        def plan(self, request_json):
            self.requests.append(request_json)
            response = PlanningResponse(_plan(), "forged" if identity == "adapter" else self.adapter_name,
                                        "forged" if identity == "model" else self.model_id)
            return asdict(response) if identity == "dict" else DerivedResponse(**asdict(response)) if identity == "subclass" else response

    adapter = ForgingAdapter()
    report = create_shadow_trial(shadow_database, "unit-shadow-suite", "replace_quantity", card.ref, adapter)
    assert len(adapter.requests) == 1 and report["outcome"] == "PLANNING_INVALID"
    raw = json.loads(shadow_database.execute("SELECT fact_json FROM shadow_trial_results").fetchone()[0])
    assert raw["invalid_response"] == "ADAPTER_IDENTITY_FAILURE"
    assert raw["response"] is None and raw["transport_category"] is None


@pytest.mark.parametrize("name,model", [("", "model"), ("adapter", " "), ("bad\x00id", "model"), (42, "model")])
def test_invalid_adapter_metadata_fails_before_durable_intent_or_call(shadow_database, name, model):
    card = _prepare(shadow_database)
    adapter = CaptureAdapter()
    adapter.adapter_name, adapter.model_id = name, model
    with pytest.raises(ValueError):
        create_shadow_trial(shadow_database, "unit-shadow-suite", "replace_quantity", card.ref, adapter)
    assert adapter.requests == []
    assert shadow_database.execute("SELECT COUNT(*) FROM shadow_trial_intents").fetchone()[0] == 0


def test_candidate_state_cannot_enter_shadow_planning(shadow_database):
    card = _prepare(shadow_database, state="CANDIDATE")
    adapter = CaptureAdapter()
    with pytest.raises(ValueError, match="SHADOW or TRUSTED"):
        create_shadow_trial(shadow_database, "unit-shadow-suite", "replace_quantity", card.ref, adapter)
    assert adapter.requests == []
    assert shadow_database.execute("SELECT COUNT(*) FROM shadow_trial_intents").fetchone()[0] == 0


def test_intent_only_remains_unknown_and_identity_is_never_reserved_twice(shadow_database):
    card = _prepare(shadow_database)
    reserve_shadow_trial(shadow_database, "unit-shadow-suite", "replace_quantity", card.ref,
                         CaptureAdapter.adapter_name, CaptureAdapter.model_id, trial_id="reserved-once")
    report = get_shadow_trial(shadow_database, "reserved-once")
    assert report["outcome"] == "TRIAL_OUTCOME_UNKNOWN" and report["result_id"] is None
    with pytest.raises(sqlite3.IntegrityError):
        reserve_shadow_trial(shadow_database, "unit-shadow-suite", "replace_quantity", card.ref,
                             CaptureAdapter.adapter_name, CaptureAdapter.model_id, trial_id="reserved-once")
    assert shadow_database.execute("SELECT COUNT(*) FROM shadow_trial_intents").fetchone()[0] == 1
    assert get_shadow_trial(shadow_database, "reserved-once")["outcome"] == "TRIAL_OUTCOME_UNKNOWN"


def test_duplicate_result_cannot_overwrite_or_trigger_another_model_call(shadow_database):
    card = _prepare(shadow_database)
    adapter = CaptureAdapter()
    report = create_shadow_trial(shadow_database, "unit-shadow-suite", "replace_quantity", card.ref, adapter)
    before = tuple(shadow_database.execute("SELECT * FROM shadow_trial_results").fetchone())
    with pytest.raises(sqlite3.IntegrityError):
        record_shadow_trial_result(shadow_database, report["trial_id"], PlanningResponse("bad", adapter.adapter_name, adapter.model_id))
    assert tuple(shadow_database.execute("SELECT * FROM shadow_trial_results").fetchone()) == before
    assert len(adapter.requests) == 1
    assert get_shadow_trial(shadow_database, report["trial_id"])["outcome"] == "SIMULATED_PASS"


def test_callers_cannot_submit_oracle_pass_or_final_state_claims(shadow_database):
    card = _prepare(shadow_database)
    reserve_shadow_trial(shadow_database, "unit-shadow-suite", "replace_quantity", card.ref,
                         CaptureAdapter.adapter_name, CaptureAdapter.model_id, trial_id="untrusted-result")
    record_shadow_trial_result(shadow_database, "untrusted-result", {
        "response_text": _plan(), "adapter_name": CaptureAdapter.adapter_name, "model_id": CaptureAdapter.model_id,
        "oracle": {"passed": True}, "final_files": _files(**{"inventory.txt": "quantity=7\n"})})
    report = get_shadow_trial(shadow_database, "untrusted-result")
    assert report["outcome"] == "PLANNING_INVALID" and report["evaluation"]["oracle"] is None


def test_query_only_trial_inspection_does_not_invoke_model_or_write(shadow_database, monkeypatch):
    card = _prepare(shadow_database)
    report = create_shadow_trial(shadow_database, "unit-shadow-suite", "replace_quantity", card.ref, CaptureAdapter())

    def forbidden(*args, **kwargs):
        pytest.fail("Read-only trial inspection invoked a model")

    monkeypatch.setattr(CaptureAdapter, "plan", forbidden)
    shadow_database.execute("PRAGMA query_only=ON")
    assert get_shadow_trial(shadow_database, report["trial_id"]) == report
    assert shadow_database.execute("PRAGMA query_only").fetchone()[0] == 1
    assert not shadow_database.in_transaction


def test_active_caller_transaction_is_preserved_without_model_call(shadow_database):
    card = _prepare(shadow_database)
    adapter = CaptureAdapter()
    shadow_database.execute("BEGIN IMMEDIATE")
    try:
        with pytest.raises(ValueError, match="active caller transaction"):
            create_shadow_trial(shadow_database, "unit-shadow-suite", "replace_quantity", card.ref, adapter)
        assert shadow_database.in_transaction and adapter.requests == []
        assert shadow_database.execute("SELECT COUNT(*) FROM shadow_trial_intents").fetchone()[0] == 0
    finally:
        shadow_database.rollback()


@pytest.mark.parametrize("field", ["oracle", "simulation", "plan_sha256"])
def test_semantically_forged_and_rehashed_result_is_rejected_after_schema_restored(shadow_database, field):
    card = _prepare(shadow_database)
    report = create_shadow_trial(shadow_database, "unit-shadow-suite", "replace_quantity", card.ref,
                                 CaptureAdapter(_plan(_step(arguments={"path": "inventory.txt", "old": "quantity=10", "new": "quantity=17"}))))
    row = shadow_database.execute("SELECT fact_json FROM shadow_trial_results").fetchone()
    value = json.loads(row[0])
    if field == "oracle":
        value["evaluation"]["oracle"]["passed"] = True
    elif field == "simulation":
        value["evaluation"]["simulation"]["final_files"] = _files(**{"inventory.txt": "quantity=7\n", "keep.txt": "keep this\r\n"})
    else:
        value["evaluation"]["plan_sha256"] = "0" * 64
    trigger = shadow_database.execute("SELECT sql FROM sqlite_master WHERE name='shadow_trial_results_no_update'").fetchone()[0]
    shadow_database.execute("DROP TRIGGER shadow_trial_results_no_update")
    shadow_database.execute("UPDATE shadow_trial_results SET fact_json=?,fact_sha256=? WHERE trial_id=?",
                            (canonical_json_bytes(value).decode(), digest(value), report["trial_id"]))
    shadow_database.execute(trigger)
    with pytest.raises(TrustIntegrityError, match="semantic evidence"):
        get_shadow_trial(shadow_database, report["trial_id"])


def _prepare_pair(connection, *, candidate_tools=FILE_TOOLS, candidate_response=None, candidate_unknown=False):
    reference = _prepare(connection, state="TRUSTED")
    manager = SkillManager(connection)
    candidate = manager.create_version(reference.skill_id, name="Candidate quantity strategy",
        description="Constructed independent test", instructions="Set exact quantity; controlled trial response decides observed outcome.",
        allowed_tools=list(candidate_tools), source=SkillSource("DERIVED", reference.ref))
    manager.promote(candidate.skill_id, candidate.skill_version, "SHADOW")
    reftrial = create_shadow_trial(connection, "unit-shadow-suite", "replace_quantity", reference.ref, CaptureAdapter())
    if candidate_unknown:
        intent = reserve_shadow_trial(connection, "unit-shadow-suite", "replace_quantity", candidate.ref,
            CaptureAdapter.adapter_name, CaptureAdapter.model_id)
        candidate_trial_id = intent.data["trial_id"]
    else:
        response = _plan(_step(arguments={"path": "inventory.txt", "old": "quantity=10", "new": "quantity=17"})) if candidate_response is None else candidate_response
        candidate_trial_id = create_shadow_trial(connection, "unit-shadow-suite", "replace_quantity", candidate.ref, CaptureAdapter(response))["trial_id"]
    pair = {"case_id": "replace_quantity", "reference_trial_id": reftrial["trial_id"],
            "candidate_trial_id": candidate_trial_id}
    return reference, candidate, pair


def _rewrite_fact_restoring_guard(connection, table, key, identity, value):
    """Corrupt a disposable database, preserving trusted DDL for semantic checks."""
    trigger_name = table + "_no_update"
    trigger = connection.execute("SELECT sql FROM sqlite_master WHERE name=?", (trigger_name,)).fetchone()[0]
    connection.execute("DROP TRIGGER " + trigger_name)
    connection.execute(f"UPDATE main.{table} SET fact_json=?,fact_sha256=? WHERE {key}=?",
                       (canonical_json_bytes(value).decode(), digest(value), identity))
    connection.execute(trigger)


def test_exact_paired_regression_denominators_and_assessment_do_not_mutate_lifecycle(shadow_database):
    reference, candidate, pair = _prepare_pair(shadow_database)
    states = [tuple(row) for row in shadow_database.execute("SELECT * FROM skill_state_events ORDER BY skill_id,skill_version,transition_seq")]
    comparison = create_skill_comparison(shadow_database, reference.ref, candidate.ref, "unit-shadow-suite", trial_pairs=[pair])
    value = comparison.data
    metrics = value["evaluation"]["metrics"]
    assert value["evaluation"]["lineage_verified"] is True and value["evaluation"]["capabilities_equal"] is True
    assert metrics["total_cases"] == metrics["eligible_cases"] == metrics["paired_regression_count"] == 1
    assert metrics["trial_count"] == metrics["valid_plan_count"] == metrics["oracle_trial_count"] == 2
    assert metrics["paired_improvement_count"] == metrics["paired_tie_count"] == 0
    assert metrics["valid_plan_rate"] == {"numerator": 2, "denominator": 2}
    assert metrics["oracle_verified_success_rate"] == {"numerator": 1, "denominator": 2}
    assessment = create_trust_assessment(shadow_database, candidate.ref, comparison_id=value["comparison_id"])
    assert assessment.data["recommendation"] == "REGRESSION_OBSERVED"
    assert assessment.data["comparison_sha256"] == comparison.fact_sha256
    assert assessment.data["evidence_refs"][0]["comparison_id"] == value["comparison_id"]
    assert get_trust_assessment(shadow_database, assessment.data["assessment_id"]) == assessment
    assert [tuple(row) for row in shadow_database.execute("SELECT * FROM skill_state_events ORDER BY skill_id,skill_version,transition_seq")] == states


def test_unknown_trial_comparison_remains_unknown_after_later_result_backfill(shadow_database):
    reference, candidate, pair = _prepare_pair(shadow_database, candidate_unknown=True)
    comparison = create_skill_comparison(shadow_database, reference.ref, candidate.ref, "unit-shadow-suite", trial_pairs=[pair])
    before = comparison.fact_json
    assert comparison.data["evaluation"]["metrics"]["unknown_trial_count"] == 1
    assert comparison.data["evaluation"]["metrics"]["eligible_cases"] == 0
    assert comparison.data["evaluation"]["pairs"][0]["observed_difference"] == "INCOMPLETE"
    record_shadow_trial_result(shadow_database, pair["candidate_trial_id"],
                               PlanningResponse(_plan(), CaptureAdapter.adapter_name, CaptureAdapter.model_id))
    assert get_shadow_trial(shadow_database, pair["candidate_trial_id"])["outcome"] == "SIMULATED_PASS"
    assert _comparison(shadow_database, comparison.data["comparison_id"]).fact_json == before
    assessment = create_trust_assessment(shadow_database, candidate.ref, comparison_id=comparison.data["comparison_id"])
    assert assessment.data["recommendation"] == "REVIEW_REQUIRED"


def test_old_shadow_trial_comparison_and_assessment_survive_legal_candidate_promotion(shadow_database):
    reference, candidate, pair = _prepare_pair(shadow_database, candidate_response=_plan())
    comparison = create_skill_comparison(shadow_database, reference.ref, candidate.ref, "unit-shadow-suite", trial_pairs=[pair])
    assessment = create_trust_assessment(shadow_database, candidate.ref, comparison_id=comparison.data["comparison_id"])
    before_trial = get_shadow_trial(shadow_database, pair["candidate_trial_id"])
    SkillManager(shadow_database).promote(candidate.skill_id, candidate.skill_version, "TRUSTED")
    assert get_shadow_trial(shadow_database, pair["candidate_trial_id"]) == before_trial
    assert _comparison(shadow_database, comparison.data["comparison_id"]) == comparison
    assert get_trust_assessment(shadow_database, assessment.data["assessment_id"]) == assessment
    report = inspect_skill_trust(shadow_database, candidate.ref, assessment_id=assessment.data["assessment_id"])
    assert report["recommendation"] == "NO_REGRESSION_OBSERVED"
    assert report["integrity_issues"] == []


def test_capability_mismatch_is_incomparable_even_when_both_plans_pass(shadow_database):
    reference, candidate, pair = _prepare_pair(shadow_database, candidate_tools=("patch_file",), candidate_response=_plan())
    comparison = create_skill_comparison(shadow_database, reference.ref, candidate.ref, "unit-shadow-suite", trial_pairs=[pair])
    assert comparison.data["evaluation"]["metrics"]["eligible_cases"] == 0
    assert comparison.data["evaluation"]["metrics"]["incomparable_count"] == 1
    assert comparison.data["evaluation"]["metrics"]["paired_tie_count"] == 0
    assessment = create_trust_assessment(shadow_database, candidate.ref, comparison_id=comparison.data["comparison_id"])
    assert assessment.data["recommendation"] == "INCOMPARABLE"


@pytest.mark.parametrize("mutation", ["denominator", "regression", "trial_identity"])
def test_rehashed_comparison_cannot_forge_metrics_or_foreign_trial_pair(shadow_database, mutation):
    reference, candidate, pair = _prepare_pair(shadow_database)
    comparison = create_skill_comparison(shadow_database, reference.ref, candidate.ref, "unit-shadow-suite", trial_pairs=[pair])
    value = comparison.data
    if mutation == "denominator":
        value["evaluation"]["metrics"]["oracle_verified_success_rate"]["denominator"] = 1
    elif mutation == "regression":
        value["evaluation"]["metrics"]["paired_regression_count"] = 0
    else:
        value["trial_pairs"][0]["candidate_trial_id"] = pair["reference_trial_id"]
    _rewrite_fact_restoring_guard(shadow_database, "skill_comparisons", "comparison_id", value["comparison_id"], value)
    with pytest.raises(TrustIntegrityError):
        _comparison(shadow_database, value["comparison_id"])


def test_foreign_version_comparison_cannot_support_reference_assessment(shadow_database):
    reference, candidate, pair = _prepare_pair(shadow_database)
    comparison = create_skill_comparison(shadow_database, reference.ref, candidate.ref, "unit-shadow-suite", trial_pairs=[pair])
    with pytest.raises(TrustIntegrityError, match="Foreign comparison"):
        create_trust_assessment(shadow_database, reference.ref, comparison_id=comparison.data["comparison_id"])
    assert shadow_database.execute("SELECT COUNT(*) FROM skill_trust_assessments").fetchone()[0] == 0


@pytest.mark.parametrize("mutation", ["denominators", "recovery_lineages", "card_sha256", "attribution"])
def test_rehashed_assessment_must_recompute_complete_historical_derived_report(shadow_database, mutation):
    card = _prepare(shadow_database)
    assessment = create_trust_assessment(shadow_database, card.ref)
    value = assessment.data
    if mutation == "denominators":
        value["history"]["denominators"]["historical_runs"] = 1000
        value["history"]["denominators"]["verified_business_task_successes"] = 999
    elif mutation == "recovery_lineages":
        value["history"]["recovery_lineages"] = [{"case_id": "invented-case", "source_run_id": "invented-source",
            "child_run_id": "invented-child", "source_execution_outcome": "UNKNOWN", "recovery_outcome": "VERIFIED_SUCCESS"}]
    elif mutation == "card_sha256":
        value["history"]["card_sha256"] = "0" * 64
    else:
        value["history"]["attribution"] = "NO_NEGATIVE_EVIDENCE"
    _rewrite_fact_restoring_guard(shadow_database, "skill_trust_assessments", "assessment_id", value["assessment_id"], value)
    with pytest.raises(TrustIntegrityError):
        get_trust_assessment(shadow_database, value["assessment_id"])


def _bound_unknown_run(connection, card, workspace, run_id):
    from axis_evo.storage import create_run, append_event
    from axis_evo.skill_binding import record_skill_invocation_binding
    from axis_evo.task_spec import task_spec_from_dict
    run = create_run(connection, task_spec_from_dict(_case()["task_spec"]), workspace, "recorded-test-boundary", run_id=run_id)
    step = PlanStep("pending", "read_file", {"path": "inventory.txt"})
    record_skill_invocation_binding(connection, run_id, "call-pending", step, card.ref)
    append_event(connection, run_id, "RUN_STARTED", {"workspace_path": run.workspace_path, "model_plugin": run.model_plugin})
    append_event(connection, run_id, "TASK_LOADED", {"task_spec_sha256": run.task_spec_sha256})
    append_event(connection, run_id, "STEP_PLANNED", {"tool_name": step.tool_name, "arguments": step.arguments},
                 step_id=step.step_id, tool_call_id="call-pending")
    return run


def test_nonempty_bound_history_inspection_classifies_unknown_without_execution(shadow_database, tmp_path):
    from axis_evo.skill_evidence import inspect_skill_evidence
    card = _prepare(shadow_database, state="TRUSTED")
    run = _bound_unknown_run(shadow_database, card, tmp_path / "uncreated-workspace", "unknown-unit-run")
    history = inspect_skill_evidence(shadow_database, card.ref)
    assert history["source_snapshot"]["selected_run_ids"] == [run.run_id]
    assert history["runs"][0]["observed_outcome"] == "EXECUTION_OUTCOME_UNKNOWN"
    assert history["runs"][0]["attribution"] == "INDETERMINATE"
    assert history["denominators"] == {"historical_runs": 1, "recovery_lineages": 0,
                                      "business_tasks": 1, "verified_business_task_successes": 0}
    assert not (tmp_path / "uncreated-workspace").exists()


def test_explicit_history_subset_is_preserved_and_new_runs_mark_existing_assessment_stale(shadow_database, tmp_path):
    from axis_evo.skill_evidence import inspect_skill_evidence
    card = _prepare(shadow_database, state="TRUSTED")
    first = _bound_unknown_run(shadow_database, card, tmp_path / "unused1", "first-history-run")
    supplied = inspect_skill_evidence(shadow_database, card.ref, run_ids=[first.run_id])
    assessment = create_trust_assessment(shadow_database, card.ref, supplied)
    second = _bound_unknown_run(shadow_database, card, tmp_path / "unused2", "second-history-run")
    assert second.run_id not in assessment.data["history"]["source_snapshot"]["selected_run_ids"]
    assert get_trust_assessment(shadow_database, assessment.data["assessment_id"]) == assessment
    report = inspect_skill_trust(shadow_database, card.ref, assessment_id=assessment.data["assessment_id"])
    assert report["freshness"] == "NEW_EVIDENCE_AVAILABLE"
    assert report["historical_denominators"]["historical_runs"] == 1
    assert report["recommendation"] == "REVIEW_REQUIRED"


def test_rehashed_assessment_cannot_anchor_noncontiguous_event_subsequence(shadow_database, tmp_path):
    card = _prepare(shadow_database, state="TRUSTED")
    run = _bound_unknown_run(shadow_database, card, tmp_path / "unused", "event-subsequence-run")
    assessment = create_trust_assessment(shadow_database, card.ref)
    value = assessment.data
    history = value["history"]
    anchored = history["source_snapshot"]["runs"][run.run_id]
    assert anchored["source"]["events"].pop(0)["seq"] == 1
    assert [event["seq"] for event in anchored["source"]["events"]] == [2, 3]
    history["source_evidence_sha256"] = digest(history["source_snapshot"])
    history["runs"][0]["source_evidence_sha256"] = digest(anchored)
    reference = value["evidence_refs"][0]
    reference["evidence_sha256"] = digest(anchored)
    _rewrite_fact_restoring_guard(shadow_database, "skill_trust_evidence_refs", "ref_id", reference["ref_id"], reference)
    _rewrite_fact_restoring_guard(shadow_database, "skill_trust_assessments", "assessment_id", value["assessment_id"], value)
    with pytest.raises(ValueError):
        get_trust_assessment(shadow_database, value["assessment_id"])


@pytest.mark.parametrize("field", ["comparison_sha256", "limitations"])
def test_rehashed_assessment_requires_explicit_not_applicable_identity_and_attribution_limits(shadow_database, field):
    card = _prepare(shadow_database)
    assessment = create_trust_assessment(shadow_database, card.ref)
    value = assessment.data
    value[field] = "0" * 64 if field == "comparison_sha256" else []
    _rewrite_fact_restoring_guard(shadow_database, "skill_trust_assessments", "assessment_id", value["assessment_id"], value)
    with pytest.raises(TrustIntegrityError):
        get_trust_assessment(shadow_database, value["assessment_id"])


def test_legal_event_prefix_growth_keeps_old_assessment_and_unknown_classification(shadow_database, tmp_path):
    from axis_evo.storage import append_event
    card = _prepare(shadow_database, state="TRUSTED")
    run = _bound_unknown_run(shadow_database, card, tmp_path / "unused", "event-prefix-run")
    assessment = create_trust_assessment(shadow_database, card.ref)
    append_event(shadow_database, run.run_id, "TOOL_INTENT", {"tool_name": "read_file", "arguments": {"path": "inventory.txt"},
        "mutating": False, "targets": []}, step_id="pending", tool_call_id="call-pending")
    assert get_trust_assessment(shadow_database, assessment.data["assessment_id"]) == assessment
    report = inspect_skill_trust(shadow_database, card.ref, assessment_id=assessment.data["assessment_id"])
    assert report["freshness"] == "NEW_EVIDENCE_AVAILABLE" and report["recommendation"] == "REVIEW_REQUIRED"
    assert assessment.data["history"]["runs"][0]["observed_outcome"] == "EXECUTION_OUTCOME_UNKNOWN"


def test_public_pytest_acceptance_is_unsupported_without_execution_fallback(shadow_database, monkeypatch):
    import subprocess
    from axis_evo import validators, tools
    definition = _case()
    definition["task_spec"]["acceptance"]["pytest"] = {"enabled": True, "args": ["-q"]}
    card = _prepare(shadow_database, definition=definition)

    def forbidden(*args, **kwargs):
        pytest.fail("Shadow public acceptance invoked real pytest or a process")

    monkeypatch.setattr(validators, "_run_pytest", forbidden)
    monkeypatch.setattr(tools.RunTestsTool, "execute", forbidden)
    monkeypatch.setattr(subprocess, "run", forbidden)
    report = create_shadow_trial(shadow_database, "unit-shadow-suite", "replace_quantity", card.ref, CaptureAdapter())
    assert report["outcome"] == "UNSUPPORTED"
    assert report["evaluation"]["plan_valid"] is True
    assert report["evaluation"]["attribution"] == "EVALUATION_UNSUPPORTED"
    assert report["evaluation"]["public_acceptance"] is None


@pytest.mark.parametrize("assertions", [
    [{"path": "inventory.txt", "operator": "equals", "expected": "quantity=99\n"}],
    [{"path": "inventory.txt", "operator": "contains", "expected": "not-present"}],
    [{"path": "missing.txt", "operator": "exists", "expected": ""}],
    [{"path": "inventory.txt", "operator": "not_exists", "expected": ""}],
    [],
], ids=["wrong-exact-bytes", "missing-content", "missing-required-file", "forbidden-file-exists", "no-acceptance"])
def test_passing_hidden_oracle_cannot_override_failed_public_acceptance(shadow_database, assertions):
    definition = _case()
    definition["task_spec"]["acceptance"]["file_assertions"] = assertions
    card = _prepare(shadow_database, definition=definition)
    report = create_shadow_trial(shadow_database, "unit-shadow-suite", "replace_quantity", card.ref, CaptureAdapter())
    evaluation = report["evaluation"]
    assert report["outcome"] == "SIMULATED_FAILURE"
    assert evaluation["plan_valid"] is True and evaluation["simulation"]["status"] == "SUCCESS"
    assert evaluation["oracle"]["passed"] is True and evaluation["public_acceptance"]["passed"] is False
    assert evaluation["failure_kind"] == "PUBLIC_ACCEPTANCE_FAILURE"
    assert evaluation["attribution"] == "INDETERMINATE"
