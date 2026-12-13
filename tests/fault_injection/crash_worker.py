"""Offline controlled child; crash seams exist only in this test program."""
import json
import os
from pathlib import Path
import sqlite3
import sys
import time

from axis_evo import runner, tools
from axis_evo.agent_episode_storage import initialize_agent_episode_schema
from axis_evo.checkpoint_storage import initialize_checkpoint_schema
from axis_evo.checkpoint_manager import create_checkpoint, ControlledCaptureBoundary
from axis_evo.planning_adapter import StaticPlanningAdapter
from axis_evo.planning_provenance import initialize_skill_planning_schema
from axis_evo.plugins import PluginRegistry
from axis_evo.skill_binding import initialize_skill_binding_schema
from axis_evo.skill_manager import SkillManager
from axis_evo.skill_planner import generate_skill_plan, execute_approved_skill_plan
from axis_evo.skill_storage import initialize_skill_schema
from axis_evo.storage import connect_database
from axis_evo.tools import PatchFileTool


def main(root, fault):
    c = connect_database(root / 'facts.sqlite3')
    for init in (initialize_skill_schema, initialize_skill_binding_schema,
                 initialize_skill_planning_schema, initialize_agent_episode_schema,
                 initialize_checkpoint_schema):
        init(c)
    assets = root / 'assets'
    (assets / 'seed').mkdir(parents=True)
    (assets / 'seed' / 'config.json').write_bytes(b'{"timeout": 10}\n')
    task = assets / 'task.json'
    task.write_text(json.dumps({'schema_version': 1, 'task_id': 'checkpoint_fault',
        'title': 'Timeout', 'goal': 'Patch timeout 10 to 15 then 20.',
        'workspace': {'seed_dir': 'seed'}, 'acceptance': {
        'pytest': {'enabled': False, 'args': []}, 'file_assertions': [
        {'path': 'config.json', 'operator': 'equals', 'expected': '{"timeout": 20}\n'}]}}), encoding='utf-8')
    manager = SkillManager(c)
    card = manager.create_version('checkpoint.fixture', name='Safe patch', description='',
        instructions='Patch exactly the stated values. Acceptance is independent.', allowed_tools=['patch_file'])
    manager.promote(card.skill_id, 1, 'SHADOW')
    manager.promote(card.skill_id, 1, 'TRUSTED')
    registry = PluginRegistry()
    registry.register(PatchFileTool())
    plan = {'schema_version': 1, 'steps': [
        {'step_id': 'first', 'tool_name': 'patch_file', 'arguments': {'path': 'config.json', 'old': '10', 'new': '15'}},
        {'step_id': 'second', 'tool_name': 'patch_file', 'arguments': {'path': 'config.json', 'old': '15', 'new': '20'}}]}
    proposal = generate_skill_plan(c, task, card.ref, registry, StaticPlanningAdapter(json.dumps(plan)))
    workspace = root / 'workspace'
    original_event = tools.append_event
    original_runner_event = runner.append_event
    original_execute = PatchFileTool.execute
    execute_entries = []

    def before_commit_exit(table):
        state = {'inserted': False}
        def authorizer(action, arg1, arg2, db, source):
            if action == sqlite3.SQLITE_INSERT and arg1 == table:
                state['inserted'] = True
            if action == sqlite3.SQLITE_TRANSACTION and arg1 == 'COMMIT' and state['inserted']:
                assert c.in_transaction
                os._exit(70)
            return sqlite3.SQLITE_OK
        c.set_authorizer(authorizer)

    def tool_event(*args, **kwargs):
        kind = str(args[2])
        second = kwargs.get('step_id') == 'second'
        if second and kind == 'TOOL_INTENT' and fault == 'F1':
            before_commit_exit('events')
        event = original_event(*args, **kwargs)
        if second and ((kind == 'TOOL_INTENT' and fault == 'F2') or (kind == 'TOOL_RESULT' and fault == 'F4')):
            assert not c.in_transaction
            os._exit(70)
        return event

    def execute(tool, sandbox, arguments):
        execute_entries.append(arguments['new'])
        (root / 'tool_execution_ledger.json').write_text(json.dumps(execute_entries), encoding='utf-8')
        result = original_execute(tool, sandbox, arguments)
        if arguments['new'] == '20' and fault == 'F3':
            assert result.status == 'SUCCESS' and not c.in_transaction
            os._exit(70)
        return result

    def runner_event(*args, **kwargs):
        event = original_runner_event(*args, **kwargs)
        if str(args[2]) == 'STEP_CONFIRMED' and kwargs.get('step_id') == 'first':
            if fault == 'F6':
                before_commit_exit('checkpoint_records')
            started = time.perf_counter()
            checkpoint = create_checkpoint(c, 'fault_run', workspace, capture_boundary=
                ControlledCaptureBoundary('fault_run', event.seq, 'test-only-synchronous-step1-barrier'))
            latency = (time.perf_counter() - started) * 1000
            if fault == 'F7':
                os._exit(70)
            (root / 'capture_metrics.json').write_text(json.dumps({'checkpoint_capture_latency_ms': latency}), encoding='utf-8')
            if fault == 'F5':
                os._exit(70)
        return event

    tools.append_event = tool_event
    runner.append_event = runner_event
    PatchFileTool.execute = execute
    run = execute_approved_skill_plan(c, proposal.proposal_id, proposal.plan_sha256, task, workspace, registry, run_id='fault_run')
    assert run.status == 'COMPLETED'
    if fault in ('F0', 'F8', 'F9'):
        create_checkpoint(c, run.run_id, workspace)
    c.close()


if __name__ == '__main__':
    main(Path(sys.argv[1]), sys.argv[2])
