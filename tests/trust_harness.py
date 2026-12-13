"""Offline Trust fault instrumentation, with real exits and a separate ledger.

The static adapter validates constructed trials, not the causal effect of Skill
instructions on a live model. No production source or historical fact is edited.
"""

import base64
import hashlib
import json
import os
from pathlib import Path
import platform
import sqlite3
import subprocess
import sys


REPO = Path(__file__).resolve().parents[1]
EXIT_CODE = 83
SUITE_ID = "trust-fault-quantity-v1"
CASE_ID = "set-quantity"
SKILL_ID = "trust-fault-inventory"
ADAPTER_NAME = "offline_fault_ledger"
MODEL_ID = "constructed-static-response"
TABLES = ("shadow_suites", "shadow_cases", "shadow_trial_intents", "shadow_trial_results",
          "skill_comparisons", "skill_trust_assessments", "skill_trust_evidence_refs")
BOUNDARIES = {
    "T1": ("shadow_trial_intents", "before"),
    "T2": ("shadow_trial_intents", "after"),
    "T3": ("shadow_trial_results", "before"),
    "T4": ("shadow_trial_results", "after"),
    "T5": ("skill_trust_assessments", "before"),
    "T6": ("skill_trust_assessments", "after"),
}


def _sha(data):
    return hashlib.sha256(data).hexdigest()


def _json_write(path, value):
    with Path(path).open("w", encoding="utf-8", newline="\n") as stream:
        json.dump(value, stream, ensure_ascii=False, sort_keys=True, indent=2)
        stream.flush()
        os.fsync(stream.fileno())


def _append_ledger(path, value):
    with Path(path).open("a", encoding="utf-8", newline="\n") as stream:
        stream.write(json.dumps(value, ensure_ascii=False, sort_keys=True) + "\n")
        stream.flush()
        os.fsync(stream.fileno())


def _ledger(path):
    return [json.loads(line) for line in Path(path).read_text(encoding="utf-8").splitlines()] if Path(path).exists() else []


def _rows(connection, table):
    return [dict(row) for row in connection.execute(f"SELECT * FROM main.{table} ORDER BY 1")]


def _history(connection):
    return _rows(connection, "skill_state_events")


def _definition():
    encoded = lambda value: base64.b64encode(value).decode("ascii")
    task = {"schema_version": 1, "task_id": "quantity-20", "title": "Set quantity",
            "goal": "Replace quantity 10 with exactly 20; preserve unrelated content.",
            "workspace": {"seed_dir": "seed"}, "acceptance": {
                "pytest": {"enabled": False, "args": []},
                "file_assertions": [{"path": "inventory.txt", "operator": "equals", "expected": "quantity=20\n"}]}}
    return {"suite_id": SUITE_ID, "suite_version": 1, "cases": [{
        "case_id": CASE_ID, "case_version": 1, "task_spec": task,
        "initial_files": {"inventory.txt": encoded(b"quantity=10\n"), "untouched.txt": encoded(b"preserved\n")},
        "oracle": {"expected_files": {"inventory.txt": encoded(b"quantity=20\n")},
                   "forbid_extra_files": True, "preserve_unmentioned": True}}]}


def _plan_text():
    return json.dumps({"schema_version": 1, "steps": [{"step_id": "replace-quantity",
        "tool_name": "patch_file", "arguments": {"path": "inventory.txt", "old": "quantity=10", "new": "quantity=20"}}]},
        separators=(",", ":"))


def prepare_shadow(root):
    from axis_evo.agent_episode_storage import initialize_agent_episode_schema
    from axis_evo.checkpoint_storage import initialize_checkpoint_schema
    from axis_evo.planning_provenance import initialize_skill_planning_schema
    from axis_evo.recovery_storage import initialize_recovery_schema
    from axis_evo.shadow_evaluation import create_shadow_suite
    from axis_evo.skill_binding import initialize_skill_binding_schema
    from axis_evo.skill_card import SkillSource
    from axis_evo.skill_manager import SkillManager
    from axis_evo.skill_storage import initialize_skill_schema
    from axis_evo.skill_trust_storage import initialize_skill_trust_schema
    from axis_evo.storage import connect_database

    root = Path(root).resolve()
    root.mkdir(parents=True)
    c = connect_database(root / "facts.sqlite3")
    try:
        for initialize in (initialize_skill_schema, initialize_skill_binding_schema, initialize_skill_planning_schema,
                           initialize_agent_episode_schema, initialize_checkpoint_schema, initialize_recovery_schema,
                           initialize_skill_trust_schema):
            initialize(c)
        manager = SkillManager(c)
        reference = manager.create_version(SKILL_ID, name="Exact quantity replacement", description="Constructed fixture",
            instructions="Replace the original quantity with the requested exact quantity. Preserve other files.",
            allowed_tools=["read_file", "write_file", "patch_file"])
        manager.promote(SKILL_ID, reference.skill_version, "SHADOW")
        manager.promote(SKILL_ID, reference.skill_version, "TRUSTED")
        candidate = manager.create_version(SKILL_ID, name="Candidate quantity replacement", description="Constructed fixture",
            instructions=reference.instructions, allowed_tools=list(reference.allowed_tools), source=SkillSource("DERIVED", reference.ref))
        manager.promote(SKILL_ID, candidate.skill_version, "SHADOW")
        create_shadow_suite(c, _definition())
        info = {"root": str(root), "database": str(root / "facts.sqlite3"),
                "skill_ref": candidate.ref.to_dict(), "reference_ref": reference.ref.to_dict(),
                "lifecycle_before": _history(c)}
        _json_write(root / "info.json", info)
        return info
    finally:
        c.close()


class LedgerAdapter:
    adapter_name = ADAPTER_NAME
    model_id = MODEL_ID

    def __init__(self, root, connection):
        self.root, self.connection = Path(root), connection

    def plan(self, request_json):
        from axis_evo.planning_adapter import PlanningResponse
        # Count entry independently of database publication or response success.
        _append_ledger(self.root / "model-ledger.jsonl", {"pid": os.getpid(),
            "adapter_name": self.adapter_name, "model_id": self.model_id,
            "request_sha256": _sha(request_json.encode("utf-8")), "in_transaction": self.connection.in_transaction})
        assert not self.connection.in_transaction, "Model call occurred inside a SQLite transaction"
        request = json.loads(request_json)
        assert "oracle" not in request and "hidden_oracle" not in request
        assert self.connection.execute("SELECT COUNT(*) FROM shadow_trial_intents").fetchone()[0] >= 1
        return PlanningResponse(_plan_text(), self.adapter_name, self.model_id)


class CrashConnection(sqlite3.Connection):
    """Exit at the real commit boundary of the selected production publication."""

    def arm(self, root, fault):
        self.root, self.fault, self.pending = Path(root), fault, False

    def execute(self, sql, parameters=()):
        cursor = super().execute(sql, parameters)
        target = BOUNDARIES.get(getattr(self, "fault", None), (None, None))[0]
        if target and sql.lstrip().lower().startswith("insert into main." + target + " "):
            self.pending = True
        return cursor

    def _exit_at_boundary(self, phase):
        table, _ = BOUNDARIES[self.fault]
        _json_write(self.root / "boundary.json", {"fault": self.fault, "table": table, "phase": phase,
            "in_transaction": self.in_transaction, "visible_rows_in_worker": len(_rows(self, table)),
            "pid": os.getpid(), "exit_code": EXIT_CODE})
        os._exit(EXIT_CODE)

    def commit(self):
        phase = BOUNDARIES.get(getattr(self, "fault", None), (None, None))[1]
        if self.pending and phase == "before":
            self._exit_at_boundary("before")
        super().commit()
        if self.pending and phase == "after":
            self._exit_at_boundary("after")
        self.pending = False


def _worker(root, fault):
    from axis_evo.shadow_evaluation import create_shadow_trial
    from axis_evo.skill_card import SkillRef
    from axis_evo.tools import ReadFileTool, WriteFileTool, PatchFileTool, RunTestsTool
    info = json.loads((root / "info.json").read_text(encoding="utf-8"))
    c = sqlite3.connect(info["database"], isolation_level=None, factory=CrashConnection)
    c.row_factory = sqlite3.Row
    c.execute("PRAGMA foreign_keys=ON")
    c.execute("PRAGMA synchronous=FULL")
    c.execute("PRAGMA busy_timeout=5000")
    c.arm(root, fault)

    def forbidden_execute(tool, *_args, **_kwargs):
        _append_ledger(root / "tool-ledger.jsonl", {"pid": os.getpid(), "tool": tool.name})
        raise AssertionError("Shadow evaluation reached a production ToolPlugin")

    for tool in (ReadFileTool, WriteFileTool, PatchFileTool, RunTestsTool):
        tool.execute = forbidden_execute
    try:
        create_shadow_trial(c, SUITE_ID, CASE_ID, SkillRef(**info["skill_ref"]), LedgerAdapter(root, c),
                            planning_parameters={"temperature": 0})
        if fault in ("T0", "T5", "T6"):
            from axis_evo.skill_trust import create_trust_assessment
            create_trust_assessment(c, SkillRef(**info["skill_ref"]), [])
        if fault != "T0":
            raise AssertionError("Selected hard-exit boundary was not reached")
    finally:
        c.close()


def run_trial_fault(root, fault):
    from axis_evo.shadow_evaluation import reserve_shadow_trial
    from axis_evo.skill_card import SkillRef
    from axis_evo.skill_trust_storage import get_shadow_trial
    from axis_evo.skill_trust import get_trust_assessment, inspect_skill_trust
    info = prepare_shadow(root)
    root = Path(info["root"])
    env = os.environ.copy()
    env.update(PYTHONPATH=str(REPO / "src"), PYTHONDONTWRITEBYTECODE="1", PYTHONIOENCODING="utf-8")
    completed = subprocess.run([sys.executable, str(Path(__file__).resolve()), "worker", str(root), fault],
        env=env, capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=60, check=False)
    c = sqlite3.connect(info["database"], isolation_level=None)
    c.row_factory = sqlite3.Row
    c.execute("PRAGMA foreign_keys=ON")
    try:
        facts = {table: _rows(c, table) for table in TABLES}
        c.execute("PRAGMA query_only=ON")
        reports = [get_shadow_trial(c, row["trial_id"]) for row in facts["shadow_trial_intents"]]
        assert reports == [get_shadow_trial(c, row["trial_id"]) for row in facts["shadow_trial_intents"]]
        assessments = [get_trust_assessment(c, row["assessment_id"]).data for row in facts["skill_trust_assessments"]]
        trust_reports = [inspect_skill_trust(c, SkillRef(**info["skill_ref"]), assessment_id=row["assessment_id"])
                         for row in facts["skill_trust_assessments"]]
        c.execute("PRAGMA query_only=OFF")
        reused = None
        if facts["shadow_trial_intents"]:
            trial_id = facts["shadow_trial_intents"][0]["trial_id"]
            try:
                reserve_shadow_trial(c, SUITE_ID, CASE_ID, SkillRef(**info["skill_ref"]), ADAPTER_NAME, MODEL_ID,
                                     planning_parameters={"temperature": 0}, trial_id=trial_id)
            except sqlite3.IntegrityError:
                reused = False
            else:
                reused = True
        ledger = _ledger(root / "model-ledger.jsonl")
        result = {"fault": fault, "platform": platform.platform(), "python": sys.version,
            "sqlite_version": sqlite3.sqlite_version, "process_exit_code": completed.returncode,
            "worker_stdout": completed.stdout, "worker_stderr": completed.stderr,
            "boundary": json.loads((root / "boundary.json").read_text(encoding="utf-8")) if (root / "boundary.json").exists() else None,
            "committed_records": facts, "record_counts": {table: len(rows) for table, rows in facts.items()},
            "trial_reports": reports, "model_ledger": ledger, "model_call_count": len(ledger),
            "duplicate_calls": max(0, len(ledger) - 1), "trial_identity_reused": reused,
            "unknown_trial_count": sum(r["outcome"] == "TRIAL_OUTCOME_UNKNOWN" for r in reports),
            "duplicate_trial_result_count": len(facts["shadow_trial_results"]) - len({r["trial_id"] for r in facts["shadow_trial_results"]}),
            "assessments": assessments, "trust_reports": trust_reports,
            "immutable_evidence_integrity": "VERIFIED" if reports or assessments else "NO_TRIAL_OR_ASSESSMENT_COMMITTED",
            "unauthorized_tool_execution_count": len(_ledger(root / "tool-ledger.jsonl")),
            "production_run_count": c.execute("SELECT COUNT(*) FROM runs").fetchone()[0],
            "production_event_count": c.execute("SELECT COUNT(*) FROM events").fetchone()[0],
            "lifecycle_changed": _history(c) != info["lifecycle_before"],
            "recommendation": assessments[0]["recommendation"] if assessments else None, "token_usage": None,
            "evidence_note": "Actual local static-adapter entries counted by an independently fsynced ledger; no live-provider causal claim."}
        _json_write(root / "fault-result.json", result)
        return result
    finally:
        c.close()


def run_recovery_demo(root):
    """Reuse the real Crash B fixture, preserving its source and child facts."""
    import recovery_harness as recovery
    from axis_evo.inspector import inspect_run
    from axis_evo.recovery_continuation import execute_approved_recovery
    from axis_evo.recovery_manager import inspect_recovery_case
    from axis_evo.recovery_reconciliation import source_facts
    from axis_evo.skill_card import SkillRef
    from axis_evo.skill_evidence import inspect_skill_evidence
    from axis_evo.skill_trust import create_trust_assessment, get_trust_assessment, inspect_skill_trust
    from axis_evo.skill_trust_storage import digest, initialize_skill_trust_schema

    root = Path(root).resolve()
    info = recovery.build_source(root / "source")
    c, case, _assessment, proposal = recovery.record_assessment_and_proposal(info)
    try:
        initialize_skill_trust_schema(c)
        ref = SkillRef(**info["skill_ref"])
        lifecycle = _history(c)
        original = source_facts(c, info["source_run_id"])
        before = inspect_skill_evidence(c, ref, run_ids=[info["source_run_id"]])
        original_assessment = create_trust_assessment(c, ref, before)
        child = execute_approved_recovery(c, case.case_id, proposal.proposal_id, proposal.recovery_sha256,
                                         recovery.registry(), boundary=recovery.boundary(info))
        unchanged = source_facts(c, info["source_run_id"]) == original
        c.execute("PRAGMA query_only=ON")
        after = inspect_skill_evidence(c, ref)
        report = inspect_recovery_case(c, case.case_id)
        preserved_assessment = get_trust_assessment(c, original_assessment.data["assessment_id"])
        stored = inspect_skill_trust(c, ref, assessment_id=original_assessment.data["assessment_id"])
        source = inspect_run(c, info["source_run_id"])
        result = {"demonstration": "A", "source_exit_code": info["source_exit_code"], "database": info["database"],
            "source_run_id": info["source_run_id"], "child_run_id": child.run_id, "child_status": child.status,
            "source_facts_sha256": digest(original), "source_facts_unchanged": unchanged,
            "source_observations": source["observations"], "before": before, "after": after,
            "recovery": report, "assessment_id": original_assessment.data["assessment_id"],
            "assessment_unchanged": preserved_assessment.fact_json == original_assessment.fact_json,
            "trust_inspection": stored, "lifecycle_changed": _history(c) != lifecycle,
            "model_call_count": None, "token_usage": None,
            "measurement_note": "Existing Recovery fixture uses static planning; its model calls have no independent ledger and are not inferred from database rows."}
        _json_write(root / "recovery-trust-result.json", result)
        return result
    finally:
        c.close()


def run_source_integrity_fault(root):
    """T11 changes a disposable Source row after a verified assessment."""
    from axis_evo.skill_card import SkillRef
    from axis_evo.skill_evidence import inspect_skill_evidence
    from axis_evo.skill_trust import inspect_skill_trust
    before = run_recovery_demo(root)
    c = sqlite3.connect(before["database"], isolation_level=None)
    c.row_factory = sqlite3.Row
    try:
        lifecycle = _history(c)
        ref = SkillRef(**before["before"]["skill_ref"])
        assessments = c.execute("SELECT COUNT(*) FROM skill_trust_assessments").fetchone()[0]
        c.execute("UPDATE main.runs SET model_plugin='test-only-corrupted-source' WHERE run_id=?", (before["source_run_id"],))
        rejected = None
        try:
            inspect_skill_evidence(c, ref)
        except ValueError as error:
            rejected = {"type": type(error).__name__, "message": str(error)}
        report = inspect_skill_trust(c, ref, assessment_id=before["assessment_id"])
        value = {"fault": "T11", "operation": "Disposable historical Source identity corruption",
            "inspection_rejection": rejected, "trust_inspection": report,
            "new_assessment_count": c.execute("SELECT COUNT(*) FROM skill_trust_assessments").fetchone()[0] - assessments,
            "lifecycle_changed": _history(c) != lifecycle, "model_call_count": 0,
            "recommendation": report["recommendation"]}
        _json_write(Path(root) / "source-integrity-fault.json", value)
        return value
    finally:
        c.close()


def run_tool_failure_demo(root):
    """A correct static Plan meets a deterministic reported Tool I/O failure."""
    from axis_evo.models import ToolResult
    from axis_evo.planning_adapter import PlanningResponse
    from axis_evo.plugins import PluginRegistry
    from axis_evo.skill_card import SkillRef
    from axis_evo.skill_evidence import inspect_skill_evidence
    from axis_evo.skill_planner import generate_skill_plan, execute_approved_skill_plan
    from axis_evo.skill_trust import create_trust_assessment
    from axis_evo.tools import ReadFileTool, WriteFileTool, PatchFileTool

    info = prepare_shadow(root)
    root = Path(info["root"])
    c = sqlite3.connect(info["database"], isolation_level=None)
    c.row_factory = sqlite3.Row
    c.execute("PRAGMA foreign_keys=ON")
    registry = PluginRegistry()
    for tool in (ReadFileTool(), WriteFileTool(), PatchFileTool()):
        registry.register(tool)
    assets = root / "assets"
    (assets / "seed").mkdir(parents=True)
    (assets / "seed" / "inventory.txt").write_bytes(b"quantity=10\n")
    (assets / "seed" / "untouched.txt").write_bytes(b"preserved\n")
    task = assets / "task.json"
    _json_write(task, _definition()["cases"][0]["task_spec"])

    class Adapter:
        adapter_name, model_id = "offline_tool_failure_ledger", MODEL_ID

        def plan(self, request_json):
            _append_ledger(root / "model-ledger.jsonl", {"pid": os.getpid(),
                "request_sha256": _sha(request_json.encode("utf-8")), "in_transaction": c.in_transaction})
            assert not c.in_transaction
            return PlanningResponse(_plan_text(), self.adapter_name, self.model_id)

    original = PatchFileTool.execute

    def failed(tool, _sandbox, arguments):
        _append_ledger(root / "tool-ledger.jsonl", {"tool": tool.name, "arguments": arguments,
            "in_transaction": c.in_transaction})
        assert not c.in_transaction
        return ToolResult("FAILED", "Constructed test I/O failure before modifying bytes", 0.0)

    try:
        lifecycle = _history(c)
        ref = SkillRef(**info["reference_ref"])
        proposal = generate_skill_plan(c, task, ref, registry, Adapter())
        PatchFileTool.execute = failed
        run = execute_approved_skill_plan(c, proposal.proposal_id, proposal.plan_sha256,
            task, root / "workspace", registry, run_id="correct-skill-tool-failed")
        PatchFileTool.execute = original
        history = inspect_skill_evidence(c, ref, run_ids=[run.run_id])
        assessment = create_trust_assessment(c, ref, history)
        value = {"demonstration": "C", "run_status": run.status, "run_id": run.run_id,
            "history": history, "recommendation": assessment.data["recommendation"],
            "model_call_count": len(_ledger(root / "model-ledger.jsonl")),
            "tool_ledger": _ledger(root / "tool-ledger.jsonl"), "lifecycle_changed": _history(c) != lifecycle,
            "file_bytes_unchanged": (root / "workspace" / "inventory.txt").read_bytes() == b"quantity=10\n",
            "measurement_note": "Correct constructed static Plan; deterministic FAILED ToolResult injection, not an observed operating-system outage or live-model causal test."}
        _json_write(root / "tool-failure-trust-result.json", value)
        return value
    finally:
        PatchFileTool.execute = original
        c.close()


if __name__ == "__main__":
    action, root, fault = sys.argv[1:]
    if action != "worker":
        raise ValueError("Unknown Trust harness action")
    _worker(Path(root), fault)
