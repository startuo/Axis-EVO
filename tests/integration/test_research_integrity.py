"""Independent SQLite/denominator checks for the disposable research boundary."""
from concurrent.futures import ThreadPoolExecutor
import csv
from pathlib import Path
import sqlite3
from threading import Barrier, Lock

import pytest

from test_research_runner import prepared, Adapter
from fixtures import evolution_support as evolution
from axis_evo import research_storage as journal
from axis_evo.research_runner import (execute_research_experiment, inspect_research_experiment,
    seal_research_experiment, export_research_results, _report, _load_protocol,
    create_research_experiment)


def test_unknown_pairs_and_families_keep_the_full_frozen_denominator(prepared, tmp_path):
    _, dataset, protocol, out, _ = prepared
    with pytest.raises(RuntimeError):
        execute_research_experiment(out, dataset, Adapter(crash=True), protocol.fact_sha256)
    report = execute_research_experiment(out, dataset, Adapter(), protocol.fact_sha256)
    a, b, c = (report['conditions'][key] for key in ('A', 'B', 'C'))
    assert (a['total'], a['passed'], a['unknown'], a['recordedNonpass']) == (2, 1, 1, 0)
    assert a['outcomeCounts'] == {'SIMULATED_PASS': 1, 'TRIAL_OUTCOME_UNKNOWN': 1}
    assert a['possibleFinalPassFractionBounds'] == [0.5, 1.0]
    assert c['trialIds'] == a['trialIds'] and b['passed'] == 2
    paired = report['pairedComparisons']['B_minus_A']
    assert (paired['allDeclaredPairs'], paired['completePairs'], paired['missingEvidencePairs']) == (2, 1, 1)
    assert paired['allDeclaredDifferenceBounds'] == [-0.5, 0.5]
    assert len(report['taskFamilies']) == 2
    assert all(family['conditions'][key]['total'] == 1 for family in report['taskFamilies'] for key in ('A', 'B', 'C'))
    assert report['actualModelCalls'] is None and report['modelCallCountBounds'] == [3, 4]
    exports = export_research_results(out, tmp_path / 'export')
    with Path(exports['csv']).open(encoding='utf-8', newline='') as stream:
        rows = list(csv.DictReader(stream))
    assert len(rows) == 6
    assert {row['trial_id'] for row in rows if row['condition'] == 'A'} == {
        row['trial_id'] for row in rows if row['condition'] == 'C'}
    assert sum(row['outcome'] == 'TRIAL_OUTCOME_UNKNOWN' for row in rows) == 2


def test_journal_immutability_and_query_only_inspection_preserve_all_facts(prepared):
    info, dataset, protocol, out, before_source = prepared
    execute_research_experiment(out, dataset, Adapter(), protocol.fact_sha256)
    seal_research_experiment(out, protocol.fact_sha256)
    c = journal.connect(out)
    try:
        before = evolution.facts(c)
        for table in journal.TABLES:
            assert before[table]
            for sql in (f'UPDATE main.{table} SET fact_json=fact_json', f'DELETE FROM main.{table}',
                        f'INSERT OR REPLACE INTO main.{table} SELECT * FROM main.{table} LIMIT 1'):
                with pytest.raises(sqlite3.IntegrityError):
                    c.execute(sql)
                assert evolution.facts(c) == before
        workspace = {str(path.relative_to(out)): path.read_bytes() for path in (out / 'workspaces').rglob('*') if path.is_file()}
        c.execute('PRAGMA query_only=ON')
        first = _report(c, _load_protocol(c))
        assert first == _report(c, _load_protocol(c)) == inspect_research_experiment(out)
        assert c.execute('PRAGMA query_only').fetchone()[0] == 1 and not c.in_transaction
        assert evolution.facts(c) == before
        assert workspace == {str(path.relative_to(out)): path.read_bytes() for path in (out / 'workspaces').rglob('*') if path.is_file()}
        assert evolution.facts(info['connection']) == before_source
    finally:
        c.close()


@pytest.mark.parametrize('failure', ['abort', 'ignore', 'commit'])
def test_failed_submission_transaction_never_dispatches_a_model(prepared, monkeypatch, failure):
    _, dataset, protocol, out, _ = prepared
    real_connect = journal.connect
    injected = []
    def connect(*args, **kwargs):
        c = real_connect(*args, **kwargs)
        if failure in ('abort', 'ignore'):
            expression = "RAISE(ABORT,'injected submission abort')" if failure == 'abort' else 'RAISE(IGNORE)'
            c.execute(f'CREATE TEMP TRIGGER submission_fault BEFORE INSERT ON main.research_submissions BEGIN SELECT {expression}; END')
        else:
            armed = False
            def authorize(action, first, second, database, source):
                nonlocal armed
                if action == sqlite3.SQLITE_INSERT and first == 'research_submissions':
                    armed = True
                if action == sqlite3.SQLITE_TRANSACTION and first == 'COMMIT' and armed:
                    injected.append('SQLITE_DENY_COMMIT')
                    armed = False
                    return sqlite3.SQLITE_DENY
                return sqlite3.SQLITE_OK
            c.set_authorizer(authorize)
        return c
    monkeypatch.setattr(journal, 'connect', connect)
    adapter = Adapter()
    with pytest.raises(sqlite3.DatabaseError):
        execute_research_experiment(out, dataset, adapter, protocol.fact_sha256)
    assert not adapter.calls
    if failure == 'commit':
        assert injected == ['SQLITE_DENY_COMMIT']
    c = real_connect(out)
    try:
        assert c.execute('SELECT count(*) FROM research_submissions').fetchone()[0] == 0
        assert c.execute('SELECT count(*) FROM research_observations').fetchone()[0] == 0
    finally:
        c.close()
    monkeypatch.setattr(journal, 'connect', real_connect)
    report = execute_research_experiment(out, dataset, adapter, protocol.fact_sha256)
    assert len(adapter.calls) == 4 and report['modelResultsRecorded'] == 4


@pytest.mark.parametrize('what', ['seed', 'task', 'oracle', 'adapter'])
def test_changed_inputs_fail_before_model_io_or_restored_workspaces(prepared, what):
    _, dataset, protocol, out, _ = prepared
    first = next(case for case in dataset.data['cases'] if case['case_role'] == 'DEVELOPMENT')
    adapter = Adapter()
    if what == 'adapter':
        adapter.campaign_transport = {'kind': 'injected-test', 'config_id': 'different-configuration'}
    else:
        relative = first[{'seed': 'seed_path', 'task': 'task_spec_path', 'oracle': 'oracle_path'}[what]]
        path = Path(dataset.root) / relative
        if what == 'seed':
            path /= 'config.txt'
        path.write_bytes(path.read_bytes() + b'changed')
    with pytest.raises((ValueError, TypeError)):
        execute_research_experiment(out, dataset, adapter, protocol.fact_sha256)
    assert not adapter.calls and not list((out / 'workspaces').iterdir())


def test_creation_rejects_but_does_not_rollback_a_caller_owned_transaction(prepared, tmp_path):
    info, dataset, protocol, _, _ = prepared
    c = info['connection']
    c.execute('CREATE TEMP TABLE caller_fact(value TEXT)')
    c.execute('BEGIN')
    c.execute("INSERT INTO caller_fact VALUES('caller still owns this')")
    with pytest.raises(ValueError):
        create_research_experiment(c, tmp_path / 'new-output', dataset, protocol, protocol.fact_sha256)
    assert c.in_transaction and c.execute('SELECT value FROM caller_fact').fetchone()[0] == 'caller still owns this'
    assert not (tmp_path / 'new-output').exists()
    c.rollback()


def test_concurrent_controllers_cannot_submit_the_same_model_attempt_twice(prepared):
    from axis_evo.shadow_evaluation import reserve_shadow_trial
    from axis_evo.skill_card import SkillRef
    from axis_evo.sandbox import Sandbox
    from axis_evo.research_dataset import load_research_case
    _, dataset, protocol, out, _ = prepared
    d = protocol.data
    c = journal.connect(out)
    try:
        # A legal prefix with all Intents reserved but no submissions yet.
        for slot in d['slots']:
            case = load_research_case(dataset, slot['case_id'])
            Sandbox.from_seed(case['seed_path'], out / 'workspaces' / slot['slot_id'])
            reserve_shadow_trial(c, d['suite_definition']['suite_id'], slot['case_id'], SkillRef(**slot['skill_ref']),
                Adapter.adapter_name, Adapter.model_id, planning_parameters={
                    'experiment_sha256': protocol.fact_sha256, 'profile': d['model_profile']}, trial_id=slot['trial_id'])
    finally:
        c.close()
    lock, barrier, seen = Lock(), Barrier(2), []
    class ConcurrentAdapter(Adapter):
        def plan(self, request):
            import json
            value = json.loads(request)
            key = (value['task_spec']['task_id'], value['skill_card']['skill_version'])
            with lock:
                seen.append(key)
                position = len(seen)
            if position <= 2:
                barrier.wait(timeout=20)
            return super().plan(request)
    adapter = ConcurrentAdapter()
    with ThreadPoolExecutor(max_workers=2) as pool:
        futures = [pool.submit(execute_research_experiment, out, dataset, adapter, protocol.fact_sha256) for _ in range(2)]
        for future in futures:
            future.result(timeout=60)
    assert len(seen) == len(set(seen)) == 4
    report = inspect_research_experiment(out)
    assert report['modelDispatchReservations'] == report['modelResultsRecorded'] == 4
