"""Explicit research harness; fresh DB/process and independent parent oracle."""
import json
import os
from pathlib import Path
import platform
import sqlite3
import subprocess
import sys
import time

from axis_evo.checkpoint_manager import verify_checkpoint
from axis_evo.inspector import inspect_run
from oracle import expected_state, inspect_external_state

REPO = Path(__file__).resolve().parents[2]
FAULTS = tuple('F' + str(n) for n in range(10))


def run_fault_case(root, fault):
    assert fault in FAULTS
    root.mkdir()
    started = time.perf_counter()
    env = os.environ.copy()
    env['PYTHONPATH'] = str(REPO / 'src')
    env["PYTHONIOENCODING"] = "utf-8"
    child = subprocess.run([sys.executable, str(Path(__file__).with_name('crash_worker.py')), str(root), fault],
        env=env, capture_output=True, text=True, encoding="utf-8", timeout=30)
    expected_exit = 0 if fault in ('F0', 'F8', 'F9') else 70
    assert child.returncode == expected_exit, child.stdout + child.stderr
    c = sqlite3.connect(root / 'facts.sqlite3', isolation_level=None)
    c.row_factory = sqlite3.Row
    try:
        checkpoints = list(c.execute('SELECT * FROM checkpoint_records ORDER BY event_cursor_seq'))
        record = checkpoints[-1] if checkpoints else None
        if fault == 'F8':
            guard = c.execute("SELECT sql FROM sqlite_master WHERE name='checkpoint_artifacts_no_update'").fetchone()[0]
            c.execute('DROP TRIGGER checkpoint_artifacts_no_update')
            c.execute('UPDATE checkpoint_artifacts SET content=? WHERE checkpoint_id=?', (b'{"timeout": 99}\n', record['checkpoint_id']))
            c.execute(guard)
        if fault == 'F9':
            (root / 'workspace' / 'config.json').write_bytes(b'{"timeout": 25}\n')
        external = inspect_external_state(root / 'workspace')
        inspector = inspect_run(c, 'fault_run')
        reports = [verify_checkpoint(c, r['checkpoint_id'], compare_workspace=True) for r in checkpoints]
        report = reports[-1] if reports else None
        events = [dict(r) for r in c.execute('SELECT * FROM events ORDER BY seq')]
        second = [e for e in events if e['step_id'] == 'second']
        proposal = dict(c.execute('SELECT * FROM plan_proposals').fetchone())
        run = dict(c.execute('SELECT * FROM runs').fetchone())
        content_bytes = c.execute('SELECT COALESCE(SUM(length(content)),0) FROM checkpoint_artifacts').fetchone()[0]
        logical_size = c.execute('SELECT COALESCE(SUM(length(CAST(snapshot_json AS BLOB))+length(CAST(workspace_manifest_json AS BLOB))),0) FROM checkpoint_records').fetchone()[0] + content_bytes
        metrics = json.loads((root / 'capture_metrics.json').read_text(encoding='utf-8')) if (root / 'capture_metrics.json').exists() else {'checkpoint_capture_latency_ms': None}
        result = {'test_case_id': fault, 'fault_point': fault, 'source_commit': subprocess.check_output(['git','rev-parse','HEAD'],cwd=REPO,text=True, encoding="utf-8").strip(),
            'python_version': platform.python_version(), 'sqlite_version': sqlite3.sqlite_version, 'os': platform.platform(),
            'fixture_identity': 'timeout10-15-20-v1', 'child_exit_code': child.returncode,
            'run_id': run['run_id'], 'run_status': run['status'], 'ended_at': run['ended_at'],
            'checkpoint_exists': bool(checkpoints), 'checkpoint_count': len(checkpoints),
            'checkpoint_id': record['checkpoint_id'] if record else None,
            'checkpoint_cursor': record['event_cursor_seq'] if record else None,
            'checkpoint_reports': reports, 'checkpoint_report': report,
            'skill_ref': {'skill_id': proposal['skill_id'], 'skill_version': proposal['skill_version']},
            'card_sha256': proposal['card_sha256'], 'plan_sha256': proposal['plan_sha256'],
            'second_tool_intent': any(e['event_type']=='TOOL_INTENT' for e in second),
            'second_tool_result': any(e['event_type']=='TOOL_RESULT' for e in second),
            'second_step_confirmed': any(e['event_type']=='STEP_CONFIRMED' for e in second),
            'tool_intent_count': sum(e['event_type']=='TOOL_INTENT' for e in events),
            'oracle_expected': expected_state(fault), 'oracle_actual': external,
            'inspector_observations': inspector['observations'], 'inspector_issues': inspector['trace']['issues'],
            'artifact_bytes_stored': content_bytes, 'checkpoint_size_bytes': logical_size,
            'stored_artifact_count': c.execute('SELECT COUNT(*) FROM checkpoint_artifacts').fetchone()[0],
            'elapsed_ms': (time.perf_counter()-started)*1000, **metrics}
        forbidden = ('CONFIRMED_EXECUTED','CONFIRMED_NOT_EXECUTED','SAFE_TO_RETRY','SAFE_TO_RESUME','SKILL_FAULT')
        text = json.dumps([inspector,reports])
        result['incorrect_factual_inferences'] = [x for x in forbidden if x in text]
        result['oracle_mismatch_count'] = int(external['state'] != expected_state(fault))
        ledger = json.loads((root / 'tool_execution_ledger.json').read_text(encoding='utf-8'))
        result['tool_execute_entries'] = ledger
        expected_entries = ['15'] if fault in ('F1','F2','F5','F6','F7') else ['15','20']
        result['unexpected_tool_invocation_count'] = int(ledger != expected_entries)
        result['incorrect_checkpoint_certification_count'] = int(fault=='F6' and bool(checkpoints))
        return result
    finally:
        c.close()
