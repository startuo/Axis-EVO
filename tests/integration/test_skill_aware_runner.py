from copy import deepcopy
import hashlib
import json
from pathlib import Path
import shutil
import sqlite3

import pytest

from axis_evo import runner
from axis_evo.hashing import canonical_json_bytes
from axis_evo.inspector import inspect_run
from axis_evo.models import PlanStep, ToolResult
from axis_evo.plugins import PluginRegistry
from axis_evo.runner import run_task
from axis_evo.sandbox import Sandbox
from axis_evo.skill_binding import initialize_skill_binding_schema, inspect_skill_trace
from axis_evo.skill_card import SkillRef, SkillSource
from axis_evo.skill_manager import SkillIntegrityError, SkillManager
from axis_evo.skill_storage import initialize_skill_schema
from axis_evo.tools import PatchFileTool, ReadFileTool, WriteFileTool, execute_tool_call


@pytest.fixture
def task_file(tmp_path):
    fixture=Path(__file__).resolve().parents[1]/"fixtures/tasks/demo_runner"
    destination=tmp_path/"task_assets"
    shutil.copytree(fixture,destination)
    return destination/"task.json"


@pytest.fixture
def plan():
    return [PlanStep("patch","patch_file",{"path":"config.json","old":'"timeout": 10',"new":'"timeout": 20'})]


@pytest.fixture
def registry():
    result=PluginRegistry()
    for tool in (PatchFileTool(),ReadFileTool(),WriteFileTool()):
        result.register(tool)
    return result


def _skill(database,tools=("patch_file",),state="TRUSTED"):
    initialize_skill_schema(database)
    initialize_skill_binding_schema(database)
    manager=SkillManager(database)
    card=manager.create_version("config.patch",name="Patch",description="",instructions="Stored instructions only",allowed_tools=list(tools))
    if state in ("SHADOW","TRUSTED"):
        manager.promote(card.skill_id,1,"SHADOW")
    if state=="TRUSTED":
        manager.promote(card.skill_id,1,"TRUSTED")
    return card


def _history(database):
    return tuple(tuple(row) for row in database.execute("SELECT * FROM skill_state_events ORDER BY 1,2,3"))


def _events(database,run_id=None):
    rows=database.execute("SELECT * FROM events ORDER BY event_pk") if run_id is None else database.execute("SELECT * FROM events WHERE run_id=? ORDER BY seq",(run_id,))
    return [{**dict(row),"payload":json.loads(row["payload_json"])} for row in rows]


def _disable_pytest(task_file):
    value=json.loads(task_file.read_text(encoding="utf-8"))
    value["acceptance"]["pytest"]["enabled"]=False
    task_file.write_text(json.dumps(value),encoding="utf-8")


def _assert_no_execution(database,workspace,history):
    assert not workspace.exists()
    assert database.execute("SELECT COUNT(*) FROM runs").fetchone()[0]==0
    assert database.execute("SELECT COUNT(*) FROM events").fetchone()[0]==0
    assert database.execute("SELECT COUNT(*) FROM skill_invocation_bindings").fetchone()[0]==0
    assert _history(database)==history


@pytest.mark.parametrize("with_schema",[False,True])
def test_legacy_execution_keeps_event_protocol_and_has_no_skill_queries(database,task_file,plan,registry,tmp_path,with_schema):
    if with_schema:
        _skill(database)
    sql=[]
    database.set_trace_callback(sql.append)
    try:
        run=run_task(database,task_file,tmp_path/"legacy",plan,registry,model_plugin="legacy_metadata",skill_ref=None)
    finally:
        database.set_trace_callback(None)
    assert run.status=="COMPLETED" and run.model_plugin=="legacy_metadata"
    assert not any("skill_" in statement.lower() or "from skills" in statement.lower() for statement in sql)
    events=_events(database)
    assert [event["event_type"] for event in events]==[
        "RUN_STARTED","TASK_LOADED","STEP_PLANNED","FILE_OBSERVED","TOOL_INTENT",
        "FILE_OBSERVED","TOOL_RESULT","STEP_CONFIRMED","VALIDATION_STARTED",
        "FILE_OBSERVED","VALIDATION_PASSED","RUN_COMPLETED"]
    assert set(events[2]["payload"])=={"tool_name","arguments"}
    assert set(events[4]["payload"])=={"tool_name","arguments","mutating","targets"}
    assert inspect_skill_trace(database,run.run_id)["mode"]=="LEGACY_UNBOUND"
    if with_schema:
        assert database.execute("SELECT COUNT(*) FROM skill_invocation_bindings").fetchone()[0]==0
    else:
        assert {row[0] for row in database.execute("SELECT name FROM sqlite_master WHERE type='table' AND name NOT LIKE 'sqlite_%'")}=={"runs","events"}


def test_trusted_bound_task_commits_binding_before_planned_intent_and_real_side_effect(database,task_file,plan,tmp_path):
    card=_skill(database)
    history=_history(database)
    path=database.execute("PRAGMA database_list").fetchone()[2]
    executed=[]
    class CommittedPatch(PatchFileTool):
        def execute(self,sandbox,arguments):
            assert not database.in_transaction
            other=sqlite3.connect(path,isolation_level=None)
            other.row_factory=sqlite3.Row
            try:
                binding=dict(other.execute("SELECT * FROM skill_invocation_bindings").fetchone())
                facts=[dict(row) for row in other.execute("SELECT * FROM events WHERE event_type IN ('STEP_PLANNED','FILE_OBSERVED','TOOL_INTENT') ORDER BY seq")]
                assert [row["event_type"] for row in facts]==["STEP_PLANNED","FILE_OBSERVED","TOOL_INTENT"]
                assert {row["tool_call_id"] for row in facts}=={binding["tool_call_id"]}
                assert binding["skill_id"]==card.skill_id and binding["skill_version"]==1
                assert binding["card_sha256"]==hashlib.sha256(card.canonical_bytes()).hexdigest()
                assert binding["arguments_sha256"]==hashlib.sha256(canonical_json_bytes(arguments)).hexdigest()
                other.execute("BEGIN IMMEDIATE")
                other.rollback()
            finally:
                other.close()
            executed.append(True)
            return super().execute(sandbox,arguments)
    tools=PluginRegistry()
    tools.register(CommittedPatch())
    sql=[]
    database.set_trace_callback(sql.append)
    try:
        run=run_task(database,task_file,tmp_path/"bound",plan,tools,skill_ref=card.ref)
    finally:
        database.set_trace_callback(None)
    assert executed and run.status=="COMPLETED"
    assert (Path(run.workspace_path)/"config.json").read_bytes()==b'{"timeout": 20}\n'
    binding_insert=next(index for index,value in enumerate(sql) if value.startswith("INSERT INTO main.skill_invocation_bindings"))
    planned_insert=next(index for index,value in enumerate(sql) if value.startswith("INSERT INTO events") and "'STEP_PLANNED'" in value)
    assert "COMMIT" in sql[binding_insert+1:planned_insert]
    report=inspect_skill_trace(database,run.run_id)
    assert report["consistent"] and report["mode"]=="SKILL_BOUND"
    invocation=report["invocations"][0]
    assert invocation["step_planned_seq"] < invocation["tool_intent_seq"] < invocation["tool_result_seq"]
    assert invocation["verified_skill"]["skill_version"]==1
    assert inspect_run(database,run.run_id)["trace"]["consistent"]
    assert _history(database)==history


@pytest.mark.parametrize("state",["CANDIDATE","SHADOW","missing"])
def test_untrusted_or_missing_version_rejects_before_workspace_and_run(database,task_file,plan,registry,tmp_path,state):
    card=_skill(database,state="CANDIDATE" if state=="missing" else state)
    ref=SkillRef(card.skill_id,2) if state=="missing" else card.ref
    history=_history(database)
    workspace=tmp_path/"rejected"
    with pytest.raises((ValueError,KeyError)):
        run_task(database,task_file,workspace,plan,registry,skill_ref=ref)
    _assert_no_execution(database,workspace,history)


class RefSubclass(SkillRef):
    pass


@pytest.mark.parametrize("ref",[{},("config.patch",1),"config.patch",True,RefSubclass("config.patch",1)])
def test_skill_binding_requires_exact_ref_and_never_falls_back(database,task_file,plan,registry,tmp_path,ref):
    _skill(database)
    history=_history(database)
    workspace=tmp_path/"rejected"
    with pytest.raises(TypeError,match="exact SkillRef"):
        run_task(database,task_file,workspace,plan,registry,skill_ref=ref)
    _assert_no_execution(database,workspace,history)


@pytest.mark.parametrize("steps",[[],[PlanStep("write","write_file",{"path":"x.txt","content":"x"})],
    [PlanStep("read","read_file",{"path":"config.json"}),PlanStep("write","write_file",{"path":"x.txt","content":"x"})],
    [PlanStep("unknown","unknown_tool",{})]])
def test_whole_plan_preflight_rejects_empty_or_unauthorized_later_step(database,task_file,registry,tmp_path,steps,monkeypatch):
    card=_skill(database,tools=["read_file"])
    history=_history(database)
    def forbidden(*args,**kwargs):
        pytest.fail("Sandbox must not be created before full Skill authorization")
    monkeypatch.setattr(Sandbox,"from_seed",forbidden)
    workspace=tmp_path/"rejected"
    with pytest.raises(ValueError):
        run_task(database,task_file,workspace,steps,registry,skill_ref=card.ref)
    _assert_no_execution(database,workspace,history)


@pytest.mark.parametrize("schema",["001","002"])
def test_bound_execution_requires_explicit_003_before_workspace(database,task_file,plan,registry,tmp_path,schema):
    if schema=="002":
        initialize_skill_schema(database)
    workspace=tmp_path/"rejected"
    with pytest.raises(ValueError,match="schema|migrations"):
        run_task(database,task_file,workspace,plan,registry,skill_ref=SkillRef("missing",1))
    assert not workspace.exists()
    assert database.execute("SELECT COUNT(*) FROM runs").fetchone()[0]==0


def test_selected_version_is_exact_and_trust_never_inherits(database,task_file,plan,registry,tmp_path):
    first=_skill(database)
    manager=SkillManager(database)
    second=manager.create_version(first.skill_id,name="v2",description="",instructions="Different data",
                                  allowed_tools=["patch_file"],source=SkillSource("DERIVED",first.ref))
    _disable_pytest(task_file)
    assert run_task(database,task_file,tmp_path/"v1",plan,registry,skill_ref=first.ref).status=="COMPLETED"
    before=_history(database)
    with pytest.raises(ValueError,match="TRUSTED"):
        run_task(database,task_file,tmp_path/"rejected_v2",plan,registry,skill_ref=second.ref)
    assert not (tmp_path/"rejected_v2").exists() and _history(database)==before
    manager.promote(second.skill_id,2,"SHADOW")
    manager.promote(second.skill_id,2,"TRUSTED")
    run=run_task(database,task_file,tmp_path/"v2",plan,registry,skill_ref=second.ref)
    assert inspect_skill_trace(database,run.run_id)["invocations"][0]["verified_skill"]["skill_version"]==2


def test_mutation_after_preflight_cannot_change_binding_planned_intent_or_tool_arguments(database,task_file,plan,tmp_path,monkeypatch):
    card=_skill(database,tools=["capture","patch_file"])
    _disable_pytest(task_file)
    arguments={"items":[{"name":"original"}],"flag":True}
    expected=deepcopy(arguments)
    steps=[PlanStep("capture","capture",arguments),*plan]
    actual=[]
    class Capture:
        name="capture"
        mutating=False
        def declared_targets(self,arguments):
            return []
        def execute(self,sandbox,arguments):
            actual.append(deepcopy(arguments))
            return ToolResult("SUCCESS","captured",0,{})
    tools=PluginRegistry()
    tools.register(Capture())
    tools.register(PatchFileTool())
    original=Sandbox.from_seed
    def mutate(seed,workspace):
        arguments["items"][0]["name"]="changed"
        return original(seed,workspace)
    monkeypatch.setattr(Sandbox,"from_seed",staticmethod(mutate))
    run=run_task(database,task_file,tmp_path/"mutation",steps,tools,skill_ref=card.ref)
    assert run.status=="COMPLETED" and actual==[expected]
    facts=[event for event in _events(database,run.run_id) if event["step_id"]=="capture"]
    assert all(event["payload"]["arguments"]==expected for event in facts if event["event_type"] in ("STEP_PLANNED","TOOL_INTENT"))
    binding=database.execute("SELECT arguments_sha256 FROM skill_invocation_bindings WHERE step_id='capture'").fetchone()[0]
    assert binding==hashlib.sha256(canonical_json_bytes(expected)).hexdigest()
    assert inspect_skill_trace(database,run.run_id)["consistent"]
    database.execute("UPDATE events SET payload_json=? WHERE event_type='STEP_PLANNED' AND step_id='capture'",
                     (json.dumps({"tool_name":"capture","arguments":arguments}),))
    assert not inspect_skill_trace(database,run.run_id)["consistent"]


@pytest.mark.parametrize("failure",["ABORT","IGNORE","COMMIT"])
def test_failed_binding_never_plans_executes_or_fabricates_terminal_result(database,task_file,plan,registry,tmp_path,failure):
    card=_skill(database)
    history=_history(database)
    if failure=="COMMIT":
        inserting=[]
        def deny(action,a,b,c,d):
            if action==sqlite3.SQLITE_INSERT and a=="skill_invocation_bindings":
                inserting.append(True)
            return sqlite3.SQLITE_DENY if inserting and action==sqlite3.SQLITE_TRANSACTION and a=="COMMIT" else sqlite3.SQLITE_OK
        database.set_authorizer(deny)
    else:
        value="RAISE(IGNORE)" if failure=="IGNORE" else "RAISE(ABORT,'blocked')"
        database.execute(f"CREATE TEMP TRIGGER reject_binding BEFORE INSERT ON skill_invocation_bindings BEGIN SELECT {value}; END")
    workspace=tmp_path/"failed_binding"
    try:
        with pytest.raises(sqlite3.DatabaseError):
            run_task(database,task_file,workspace,plan,registry,skill_ref=card.ref)
    finally:
        database.set_authorizer(None)
    assert not database.in_transaction
    assert [event["event_type"] for event in _events(database)]==["RUN_STARTED","TASK_LOADED"]
    assert database.execute("SELECT COUNT(*) FROM skill_invocation_bindings").fetchone()[0]==0
    assert tuple(database.execute("SELECT status,ended_at FROM runs").fetchone())==("RUNNING",None)
    assert (workspace/"config.json").read_bytes()==(task_file.parent/"seed/config.json").read_bytes()
    assert _history(database)==history


@pytest.mark.parametrize("status",["FAILED","TIMEOUT","EXCEPTION"])
def test_bound_tool_outcomes_do_not_mutate_lifecycle_or_change_failure_semantics(database,task_file,plan,tmp_path,status):
    card=_skill(database)
    history=_history(database)
    class Failure(PatchFileTool):
        def execute(self,sandbox,arguments):
            if status=="EXCEPTION":
                raise RuntimeError("unexpected execution failure")
            return ToolResult(status,"reported failure",1,{})
    tools=PluginRegistry()
    tools.register(Failure())
    steps=[*plan,PlanStep("later","patch_file",plan[0].arguments)]
    if status=="EXCEPTION":
        with pytest.raises(RuntimeError):
            run_task(database,task_file,tmp_path/"failure",steps,tools,skill_ref=card.ref)
        assert tuple(database.execute("SELECT status,ended_at FROM runs").fetchone())==("RUNNING",None)
        assert not any(event["event_type"] in ("TOOL_RESULT","STEP_CONFIRMED","RUN_FAILED") for event in _events(database))
    else:
        run=run_task(database,task_file,tmp_path/"failure",steps,tools,skill_ref=card.ref)
        assert run.status=="FAILED"
        assert [event["event_type"] for event in _events(database)][-3:]==["TOOL_RESULT","STEP_CONFIRMED","RUN_FAILED"]
        confirmation=next(event for event in _events(database) if event["event_type"]=="STEP_CONFIRMED")
        assert confirmation["payload"]["tool_status"]==status
        assert inspect_run(database,run.run_id)["trace"]["consistent"]
    assert database.execute("SELECT COUNT(*) FROM skill_invocation_bindings").fetchone()[0]==1
    assert _history(database)==history
    assert not any(event["event_type"]=="VALIDATION_STARTED" for event in _events(database))
    run_id=database.execute("SELECT run_id FROM runs").fetchone()[0]
    assert inspect_skill_trace(database,run_id)["consistent"]


@pytest.mark.parametrize("corruption",["hash","history","source","missing"])
def test_bound_execution_refuses_corrupt_registry_before_external_setup(database,task_file,plan,registry,tmp_path,corruption):
    card=_skill(database)
    if corruption=="hash":
        database.execute("DROP TRIGGER skill_versions_no_update")
        database.execute("UPDATE skill_versions SET card_sha256=?",("0"*64,))
    elif corruption=="source":
        database.execute("DROP TRIGGER skill_versions_no_update")
        database.execute("UPDATE skill_versions SET source_kind='DERIVED',source_skill_id=skill_id,source_skill_version=1")
    elif corruption=="history":
        database.execute("DROP TRIGGER skill_state_events_no_delete")
        database.execute("DELETE FROM skill_state_events")
    else:
        database.execute("DROP TRIGGER skill_versions_no_delete")
        database.execute("PRAGMA foreign_keys=OFF")
        database.execute("DELETE FROM skill_versions")
        database.execute("PRAGMA foreign_keys=ON")
    history=_history(database)
    workspace=tmp_path/"corrupt"
    with pytest.raises((SkillIntegrityError,KeyError)):
        run_task(database,task_file,workspace,plan,registry,skill_ref=card.ref)
    _assert_no_execution(database,workspace,history)


def test_old_primitive_bypass_is_reported_as_unbound_invocation(database,task_file,plan,registry,tmp_path):
    card=_skill(database)
    _disable_pytest(task_file)
    run=run_task(database,task_file,tmp_path/"bound",plan,registry,skill_ref=card.ref)
    step=PlanStep("bypass","read_file",{"path":"config.json"})
    execute_tool_call(database,run.run_id,Sandbox(run.workspace_path),ReadFileTool(),step,"bypassed_call")
    report=inspect_skill_trace(database,run.run_id)
    assert not report["consistent"]
    assert any(issue["code"]=="UNBOUND_TOOL_INVOCATION" and issue["tool_call_id"]=="bypassed_call" for issue in report["issues"])
