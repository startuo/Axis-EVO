"""Real process death at Agent/Runner boundaries; no synthetic tool facts."""

import json
import os
from pathlib import Path
import sqlite3
import subprocess
import sys

import pytest

from axis_evo.agent_loop import inspect_agent_episode, propose_next_attempt, execute_approved_attempt
from axis_evo.inspector import inspect_run
from axis_evo.planning_adapter import StaticPlanningAdapter
from axis_evo.planning_provenance import get_plan_proposal, inspect_planning_provenance
from axis_evo.plugins import PluginRegistry
from axis_evo.skill_binding import inspect_skill_trace
from axis_evo.tools import PatchFileTool


CHILD = r'''
import json,os,sys
from pathlib import Path
from axis_evo import agent_loop,planning_provenance
from axis_evo.agent_episode_storage import initialize_agent_episode_schema
from axis_evo.agent_loop import create_agent_episode,propose_next_attempt,execute_approved_attempt
from axis_evo.planning_adapter import StaticPlanningAdapter
from axis_evo.planning_provenance import initialize_skill_planning_schema
from axis_evo.plugins import PluginRegistry
from axis_evo.skill_binding import initialize_skill_binding_schema
from axis_evo.skill_manager import SkillManager
from axis_evo.skill_storage import initialize_skill_schema
from axis_evo.storage import connect_database
from axis_evo.tools import PatchFileTool
root=Path(sys.argv[1]); boundary=sys.argv[2]
c=connect_database(root/'facts.sqlite3')
initialize_skill_schema(c); initialize_skill_binding_schema(c)
initialize_skill_planning_schema(c); initialize_agent_episode_schema(c)
assets=root/'assets'; (assets/'seed').mkdir(parents=True)
(assets/'seed/config.json').write_bytes(b'{"timeout": 10}\n')
task=assets/'task.json'
task.write_text(json.dumps({'schema_version':1,'task_id':'agent_crash','title':'Timeout','goal':'Set timeout to 20',
 'workspace':{'seed_dir':'seed'},'acceptance':{'pytest':{'enabled':False,'args':[]},
 'file_assertions':[{'path':'config.json','operator':'contains','expected':'"timeout": 20'}]}}),encoding='utf-8')
work=root/'workspaces'; work.mkdir()
m=SkillManager(c);card=m.create_version('agent.crash',name='Crash test',description='',
 instructions='Patch the timeout from the original seed.',allowed_tools=['patch_file'])
m.promote(card.skill_id,1,'SHADOW');m.promote(card.skill_id,1,'TRUSTED')
registry=PluginRegistry();registry.register(PatchFileTool())
e=create_agent_episode(c,task,card.ref,work,'offline_static','offline',episode_id='agent_crash')
def adapter(value):
 return StaticPlanningAdapter(json.dumps({'schema_version':1,'steps':[{'step_id':'patch','tool_name':'patch_file',
 'arguments':{'path':'config.json','old':'"timeout": 10','new':f'"timeout": {value}'}}]}))
if boundary=='before_allocate':os._exit(70)
if boundary=='after_allocate':
 class ExitAdapter:
  adapter_name='offline_static';model_id='offline'
  def plan(self,request):
   assert not c.in_transaction
   assert c.execute('SELECT COUNT(*) FROM agent_attempts').fetchone()[0]==1
   os._exit(70)
 propose_next_attempt(c,e.episode_id,task,registry,ExitAdapter())
if boundary=='after_proposal':
 def exit_before_outcome(*args,**kwargs):os._exit(70)
 agent_loop._record_outcome=exit_before_outcome
if boundary=='crash_b':
 p=propose_next_attempt(c,e.episode_id,task,registry,adapter(15))
 assert execute_approved_attempt(c,e.episode_id,p.proposal_id,p.plan_sha256,task,registry).status=='FAILED'
p=propose_next_attempt(c,e.episode_id,task,registry,adapter(20))
if boundary=='after_outcome':os._exit(70)
if boundary=='after_dispatch':
 def exit_before_runner(*args,**kwargs):
  assert not c.in_transaction
  assert c.execute('SELECT COUNT(*) FROM agent_dispatches').fetchone()[0]==1
  os._exit(70)
 agent_loop.execute_approved_skill_plan=exit_before_runner
if boundary=='after_link':
 original=planning_provenance.record_plan_run_link
 def exit_after_link(*args,**kwargs):
  original(*args,**kwargs);assert not c.in_transaction;os._exit(70)
 planning_provenance.record_plan_run_link=exit_after_link
if boundary=='crash_b':
 original=PatchFileTool.execute
 def effect_and_exit(tool,sandbox,arguments):
  assert not c.in_transaction
  assert c.execute("SELECT COUNT(*) FROM events WHERE event_type='TOOL_INTENT'").fetchone()[0]==2
  assert original(tool,sandbox,arguments).status=='SUCCESS'
  os._exit(70)
 PatchFileTool.execute=effect_and_exit
execute_approved_attempt(c,e.episode_id,p.proposal_id,p.plan_sha256,task,registry)
raise AssertionError('Hard exit boundary not reached')
'''


@pytest.mark.parametrize("boundary", ["before_allocate", "after_allocate", "after_proposal",
    "after_outcome", "after_dispatch", "after_link", "crash_b"])
def test_agent_real_hard_exit_preserves_only_committed_prefix(tmp_path, boundary):
    env = os.environ.copy()
    env["PYTHONPATH"] = str(Path(__file__).resolve().parents[2] / "src")
    env["PYTHONIOENCODING"] = "utf-8"
    child = subprocess.run([sys.executable, "-c", CHILD, str(tmp_path), boundary],
        env=env, capture_output=True, text=True, encoding="utf-8", timeout=45)
    assert child.returncode == 70, child.stdout + child.stderr
    c = sqlite3.connect(tmp_path / "facts.sqlite3", isolation_level=None)
    c.row_factory = sqlite3.Row
    c.execute("PRAGMA foreign_keys=ON")
    try:
        tables = ("runs", "events", "skills", "skill_versions", "skill_state_events",
            "skill_invocation_bindings", "plan_proposals", "plan_run_links",
            "agent_episodes", "agent_attempts", "agent_attempt_facts", "agent_dispatches")
        def facts():
            return {t: [tuple(r) for r in c.execute(f"SELECT * FROM {t} ORDER BY 1,2")] for t in tables}
        before = facts()
        c.execute("PRAGMA query_only=ON")
        report = inspect_agent_episode(c, "agent_crash")
        assert report["integrity_issues"] == []
        if boundary == "before_allocate":
            assert report["state"] == "EPISODE_CREATED" and report["attempt_count"] == 0
        elif boundary == "after_outcome":
            assert report["state"] == "AWAITING_APPROVAL"
        else:
            assert report["state"] == "HALTED_UNKNOWN"
        assert facts() == before
        c.execute("PRAGMA query_only=OFF")
        if boundary in ("after_allocate", "after_proposal", "after_dispatch", "after_link", "crash_b"):
            registry = PluginRegistry(); registry.register(PatchFileTool())
            with pytest.raises(ValueError):
                propose_next_attempt(c, "agent_crash", tmp_path / "assets/task.json", registry, StaticPlanningAdapter("invalid response must never be requested"))
            assert facts() == before
        if boundary in ("after_allocate", "after_proposal"):
            assert not before["runs"] and not before["events"] and not before["agent_attempt_facts"]
            assert bool(before["plan_proposals"]) == (boundary == "after_proposal")
        if boundary in ("after_outcome", "after_dispatch"):
            assert before["plan_proposals"] and before["agent_attempt_facts"]
            assert not before["runs"] and not before["events"]
        if boundary == "after_dispatch":
            d = c.execute("SELECT * FROM agent_dispatches").fetchone()
            p = get_plan_proposal(c, d["proposal_id"])
            registry = PluginRegistry(); registry.register(PatchFileTool())
            with pytest.raises(ValueError):
                execute_approved_attempt(c, "agent_crash", p.proposal_id, p.plan_sha256, tmp_path / "assets/task.json", registry)
            from axis_evo.skill_planner import execute_approved_skill_plan
            with pytest.raises(ValueError):
                execute_approved_skill_plan(c, p.proposal_id, p.plan_sha256, tmp_path / "assets/task.json",
                    Path(d["workspace_path"]), registry, run_id=d["reserved_run_id"])
            assert not Path(d["workspace_path"]).exists() and facts() == before
        if boundary in ("after_link", "crash_b"):
            d = c.execute("SELECT * FROM agent_dispatches ORDER BY attempt_no DESC").fetchone()
            run_id = d["reserved_run_id"]
            p = get_plan_proposal(c, d["proposal_id"])
            assert p.plan_sha256 == d["approved_plan_sha256"]
            assert p.skill_ref.skill_id == "agent.crash" and p.skill_ref.skill_version == 1
            assert c.execute("SELECT status,ended_at FROM runs WHERE run_id=?", (run_id,)).fetchone()[:] == ("RUNNING", None)
            planning = inspect_planning_provenance(c, run_id)
            skill = inspect_skill_trace(c, run_id)
            legacy = inspect_run(c, run_id)
            assert planning["consistent"] and skill["consistent"] and legacy["trace"]["consistent"]
            if boundary == "after_link":
                assert not before["events"] and not before["skill_invocation_bindings"]
                assert legacy["observations"] == ["UNFINISHED_RUN"]
            else:
                assert set(legacy["observations"]) == {"UNFINISHED_RUN", "EXECUTION_RESULT_UNKNOWN", "EXTERNAL_STATE_CHANGED"}
                events = c.execute("SELECT * FROM events WHERE run_id=? ORDER BY seq", (run_id,)).fetchall()
                assert [e["event_type"] for e in events] == ["RUN_STARTED", "TASK_LOADED", "STEP_PLANNED", "FILE_OBSERVED", "TOOL_INTENT"]
                binding = c.execute("SELECT * FROM skill_invocation_bindings WHERE run_id=?", (run_id,)).fetchone()
                assert binding["card_sha256"] == p.card_sha256
                assert binding["skill_id"] == p.skill_ref.skill_id and binding["skill_version"] == 1
                assert (Path(d["workspace_path"]) / "config.json").read_bytes() == b'{"timeout": 20}\n'
                first = c.execute("SELECT workspace_path FROM agent_dispatches WHERE attempt_no=1").fetchone()[0]
                assert (Path(first) / "config.json").read_bytes() == b'{"timeout": 15}\n'
                assert (tmp_path / "assets/seed/config.json").read_bytes() == b'{"timeout": 10}\n'
                request = json.loads(p.request_json)
                assert request["agent_feedback"]["prior_evidence"]["failure_kind"] == "VALIDATION_FAILED"
            assert facts() == before
        encoded = json.dumps(report, allow_nan=False)
        assert all(term not in encoded for term in ("CONFIRMED_EXECUTED", "SAFE_TO_RETRY", "SKILL_FAULT", "AUTO_REPAIR"))
    finally:
        c.close()
