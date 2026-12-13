import hashlib
import json
import os
from pathlib import Path
import sqlite3
import subprocess
import sys

import pytest

from axis_evo.inspector import inspect_run
from axis_evo.skill_binding import inspect_skill_trace


TASK=Path(__file__).resolve().parents[1]/"fixtures/tasks/demo_runner/task.json"
BEFORE=(TASK.parent/"seed/config.json").read_bytes()
AFTER=b'{"timeout": 20}\n'
CHILD=r'''
import os,sys
from axis_evo import runner
from axis_evo.models import PlanStep
from axis_evo.plugins import PluginRegistry
from axis_evo.skill_binding import initialize_skill_binding_schema
from axis_evo.skill_manager import SkillManager
from axis_evo.skill_storage import initialize_skill_schema
from axis_evo.storage import connect_database
from axis_evo.tools import WriteFileTool

connection=connect_database(sys.argv[1])
initialize_skill_schema(connection)
initialize_skill_binding_schema(connection)
manager=SkillManager(connection)
card=manager.create_version("crash.write",name="write",description="",instructions="Not executed as code",allowed_tools=["write_file"])
manager.promote(card.skill_id,1,"SHADOW")
manager.promote(card.skill_id,1,"TRUSTED")
class CrashWrite(WriteFileTool):
    def execute(self,sandbox,arguments):
        assert not connection.in_transaction
        assert connection.execute("SELECT COUNT(*) FROM skill_invocation_bindings").fetchone()[0]==1
        assert super().execute(sandbox,arguments).status=="SUCCESS"
        os._exit(70)
if sys.argv[4]=="before_planned":
    original=runner.record_skill_invocation_binding
    def committed_then_exit(*args,**kwargs):
        value=original(*args,**kwargs)
        assert not connection.in_transaction
        os._exit(70)
    runner.record_skill_invocation_binding=committed_then_exit
registry=PluginRegistry()
registry.register(CrashWrite())
runner.run_task(connection,sys.argv[2],sys.argv[3],
    [PlanStep("write","write_file",{"path":"config.json","content":'{"timeout": 20}\n'})],
    registry,run_id="run_crash",skill_ref=card.ref)
'''


@pytest.mark.parametrize("boundary",["before_planned","after_effect"])
def test_real_skill_bound_hard_crash_preserves_binding_and_factual_evidence(tmp_path,boundary):
    path=tmp_path/"facts.sqlite3"
    workspace=tmp_path/"workspace"
    env=os.environ.copy()
    env["PYTHONPATH"]=str(Path(__file__).resolve().parents[2]/"src")
    env["PYTHONIOENCODING"] = "utf-8"
    child=subprocess.run([sys.executable,"-c",CHILD,str(path),str(TASK),str(workspace),boundary],
                         env=env,capture_output=True,text=True, encoding="utf-8",timeout=20)
    assert child.returncode==70,child.stdout+child.stderr
    assert (workspace/"config.json").read_bytes()==(BEFORE if boundary=="before_planned" else AFTER)
    connection=sqlite3.connect(path,isolation_level=None)
    connection.row_factory=sqlite3.Row
    try:
        before={name:tuple(tuple(row) for row in connection.execute(f"SELECT * FROM {name} ORDER BY 1,2"))
                for name in ("runs","events","skills","skill_versions","skill_state_events","skill_invocation_bindings")}
        binding=dict(connection.execute("SELECT * FROM skill_invocation_bindings").fetchone())
        version=dict(connection.execute("SELECT * FROM skill_versions").fetchone())
        assert binding["skill_id"]=="crash.write" and binding["skill_version"]==1
        assert binding["card_sha256"]==version["card_sha256"]==hashlib.sha256(version["card_json"].encode()).hexdigest()
        assert tuple(connection.execute("SELECT status,ended_at FROM runs").fetchone())==("RUNNING",None)
        facts=[dict(row) for row in connection.execute("SELECT * FROM events ORDER BY seq")]
        assert all(fact["event_type"] not in ("TOOL_RESULT","STEP_CONFIRMED","RUN_FAILED","RUN_COMPLETED") for fact in facts)
        if boundary=="before_planned":
            assert [fact["event_type"] for fact in facts]==["RUN_STARTED","TASK_LOADED"]
        else:
            assert [fact["event_type"] for fact in facts]==["RUN_STARTED","TASK_LOADED","STEP_PLANNED","FILE_OBSERVED","TOOL_INTENT"]
            intent=json.loads(facts[-1]["payload_json"])
            assert intent["targets"][0]["before_sha256"]==hashlib.sha256(BEFORE).hexdigest()
            assert intent["targets"][0]["size_bytes"]==len(BEFORE)
            assert {fact["tool_call_id"] for fact in facts[2:]}=={binding["tool_call_id"]}
        connection.execute("PRAGMA query_only=ON")
        provenance=inspect_skill_trace(connection,"run_crash")
        inspector=inspect_run(connection,"run_crash")
        assert provenance["consistent"] and inspector["trace"]["consistent"]
        assert provenance["invocations"][0]["binding_persisted"]
        assert provenance["invocations"][0]["verified_skill"]["skill_id"]=="crash.write"
        assert provenance["invocations"][0]["tool_result_seq"] is None
        assert set(inspector["observations"])==({"UNFINISHED_RUN"} if boundary=="before_planned" else
            {"UNFINISHED_RUN","EXECUTION_RESULT_UNKNOWN","EXTERNAL_STATE_CHANGED"})
        output=json.dumps(provenance,allow_nan=False)+json.dumps(inspector,allow_nan=False)
        assert all(term not in output for term in ("CONFIRMED_EXECUTED","CONFIRMED_NOT_EXECUTED","SKILL_FAULT","NON_SKILL_FAULT","retry_safe"))
        assert before=={name:tuple(tuple(row) for row in connection.execute(f"SELECT * FROM {name} ORDER BY 1,2")) for name in before}
        assert [row[0] for row in connection.execute("SELECT state FROM skill_state_events ORDER BY transition_seq")]==["CANDIDATE","SHADOW","TRUSTED"]
        connection.execute("PRAGMA query_only=OFF")
        with pytest.raises(sqlite3.IntegrityError):
            connection.execute("UPDATE skill_invocation_bindings SET tool_name='patch_file'")
        with pytest.raises(sqlite3.IntegrityError):
            connection.execute("DELETE FROM skill_invocation_bindings")
    finally:
        connection.close()
