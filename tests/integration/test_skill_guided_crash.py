"""Hard process exits using real production planning, Runner, tools and SQLite."""

import hashlib
import json
import os
from pathlib import Path
import sqlite3
import subprocess
import sys

import pytest

from axis_evo.inspector import inspect_run
from axis_evo.planning_provenance import get_plan_proposal, inspect_planning_provenance
from axis_evo.skill_binding import inspect_skill_trace


TASK = Path(__file__).resolve().parents[1] / "fixtures/tasks/demo_runner/task.json"
CHILD = r'''
import json,os,sys
from axis_evo import planning_provenance
from axis_evo.planning_adapter import StaticPlanningAdapter
from axis_evo.planning_provenance import initialize_skill_planning_schema
from axis_evo.plugins import PluginRegistry
from axis_evo.skill_binding import initialize_skill_binding_schema
from axis_evo.skill_manager import SkillManager
from axis_evo.skill_planner import generate_skill_plan,execute_approved_skill_plan
from axis_evo.skill_storage import initialize_skill_schema
from axis_evo.storage import connect_database
from axis_evo.tools import WriteFileTool,ReadFileTool

c=connect_database(sys.argv[1])
initialize_skill_schema(c)
initialize_skill_binding_schema(c)
initialize_skill_planning_schema(c)
m=SkillManager(c)
card=m.create_version("guided.crash",name="Crash probe",description="",
    instructions="Write exactly the requested timeout. Independent Acceptance is authoritative.",
    allowed_tools=["write_file","read_file"])
m.promote(card.skill_id,1,"SHADOW")
m.promote(card.skill_id,1,"TRUSTED")
registry=PluginRegistry()
registry.register(WriteFileTool())
registry.register(ReadFileTool())
boundary=sys.argv[4]
if boundary=="before_planning":
    os._exit(70)
steps=[{"step_id":"write","tool_name":"write_file","arguments":{
    "path":"config.json","content":'{"timeout": 20}\n'}}]
if boundary=="second_tool":
    steps.insert(0,{"step_id":"read","tool_name":"read_file","arguments":{"path":"config.json"}})
plan=json.dumps({"schema_version":1,"steps":steps})
proposal=generate_skill_plan(c,sys.argv[2],card.ref,registry,StaticPlanningAdapter(plan))
if boundary=="after_proposal":
    os._exit(70)
if boundary=="after_link":
    original_link=planning_provenance.record_plan_run_link
    def linked_exit(*args,**kwargs):
        original_link(*args,**kwargs)
        assert not c.in_transaction
        os._exit(70)
    planning_provenance.record_plan_run_link=linked_exit
original_execute=WriteFileTool.execute
def effect_then_exit(tool,sandbox,arguments):
    assert not c.in_transaction
    assert c.execute("SELECT COUNT(*) FROM plan_run_links").fetchone()[0]==1
    assert c.execute("SELECT COUNT(*) FROM events WHERE event_type='TOOL_INTENT' AND step_id='write'").fetchone()[0]==1
    assert original_execute(tool,sandbox,arguments).status=="SUCCESS"
    os._exit(70)
WriteFileTool.execute=effect_then_exit
execute_approved_skill_plan(c,proposal.proposal_id,proposal.plan_sha256,sys.argv[2],sys.argv[3],registry,run_id="guided_crash")
'''


@pytest.mark.parametrize("boundary", ["before_planning", "after_proposal", "after_link", "crash_b", "second_tool"])
def test_real_skill_guided_hard_crash_preserves_only_committed_facts(tmp_path, boundary):
    path, workspace = tmp_path / "facts.sqlite3", tmp_path / "workspace"
    env = os.environ.copy()
    env["PYTHONPATH"] = str(Path(__file__).resolve().parents[2] / "src")
    env["PYTHONIOENCODING"] = "utf-8"
    child = subprocess.run([sys.executable, "-c", CHILD, str(path), str(TASK), str(workspace), boundary],
        env=env, capture_output=True, text=True, encoding="utf-8", timeout=30)
    assert child.returncode == 70, child.stdout + child.stderr
    connection = sqlite3.connect(path, isolation_level=None)
    connection.row_factory = sqlite3.Row
    try:
        tables = ("runs", "events", "skills", "skill_versions", "skill_state_events",
                  "skill_invocation_bindings", "plan_proposals", "plan_run_links")
        before = {table: tuple(tuple(row) for row in connection.execute(f"SELECT * FROM {table} ORDER BY 1,2")) for table in tables}
        if boundary == "before_planning":
            assert not before["plan_proposals"] and not before["runs"] and not before["events"]
            assert not workspace.exists()
            return
        proposal_id = connection.execute("SELECT proposal_id FROM plan_proposals").fetchone()[0]
        proposal = get_plan_proposal(connection, proposal_id)
        assert proposal.skill_ref.skill_id == "guided.crash" and proposal.skill_ref.skill_version == 1
        assert proposal.plan_sha256 == hashlib.sha256(proposal.plan_json.encode()).hexdigest()
        if boundary == "after_proposal":
            assert not before["runs"] and not before["events"] and not workspace.exists()
            assert not before["plan_run_links"]
            return
        link = connection.execute("SELECT * FROM plan_run_links").fetchone()
        assert link["proposal_id"] == proposal_id and link["approved_plan_sha256"] == proposal.plan_sha256
        assert tuple(connection.execute("SELECT status,ended_at FROM runs").fetchone()) == ("RUNNING", None)
        connection.execute("PRAGMA query_only=ON")
        report = inspect_planning_provenance(connection, "guided_crash")
        inspector = inspect_run(connection, "guided_crash")
        skill = inspect_skill_trace(connection, "guided_crash")
        assert report["consistent"] and inspector["trace"]["consistent"] and skill["consistent"]
        events = list(connection.execute("SELECT * FROM events ORDER BY seq"))
        if boundary == "after_link":
            assert events == [] and before["skill_invocation_bindings"] == ()
            assert (workspace / "config.json").read_bytes() == b'{"timeout": 10}\n'
            assert all(step["tool_call_id"] is None for step in report["steps"])
            assert set(inspector["observations"]) == {"UNFINISHED_RUN"}
        else:
            assert (workspace / "config.json").read_bytes() == b'{"timeout": 20}\n'
            binding = connection.execute("SELECT * FROM skill_invocation_bindings WHERE step_id='write'").fetchone()
            version = connection.execute("SELECT * FROM skill_versions").fetchone()
            assert binding["card_sha256"] == proposal.card_sha256 == version["card_sha256"]
            assert binding["skill_id"] == proposal.skill_ref.skill_id and binding["skill_version"] == 1
            invocation = [event for event in events if event["tool_call_id"] == binding["tool_call_id"]]
            assert [event["event_type"] for event in invocation] == ["STEP_PLANNED", "FILE_OBSERVED", "TOOL_INTENT"]
            assert json.loads(invocation[-1]["payload_json"])["targets"][0]["before_sha256"] == hashlib.sha256(b'{"timeout": 10}\n').hexdigest()
            assert report["steps"][-1]["tool_intent_seq"] is not None
            assert report["steps"][-1]["tool_result_seq"] is None
            if boundary == "second_tool":
                assert report["steps"][0]["tool_result_seq"] is not None
            assert set(inspector["observations"]) == {"UNFINISHED_RUN", "EXECUTION_RESULT_UNKNOWN", "EXTERNAL_STATE_CHANGED"}
        output = json.dumps([report, inspector, skill], allow_nan=False)
        assert all(term not in output for term in ("CONFIRMED_EXECUTED", "CONFIRMED_NOT_EXECUTED", "SAFE_TO_RETRY", "SKILL_FAULT", "REPLAY", "RESUME"))
        assert before == {table: tuple(tuple(row) for row in connection.execute(f"SELECT * FROM {table} ORDER BY 1,2")) for table in tables}
    finally:
        connection.close()
