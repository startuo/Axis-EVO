"""Private storage regressions for immutable evaluation evidence and real SQL failures."""

import base64
from concurrent.futures import ThreadPoolExecutor
from copy import deepcopy
import json
import sqlite3
from threading import Barrier

import pytest

from axis_evo.agent_episode_storage import initialize_agent_episode_schema
from axis_evo.checkpoint_storage import initialize_checkpoint_schema
from axis_evo.hashing import canonical_json_bytes
from axis_evo.planning_adapter import PlanningResponse
from axis_evo.planning_provenance import initialize_skill_planning_schema
from axis_evo.recovery_storage import initialize_recovery_schema
from axis_evo.shadow_evaluation import (
    create_shadow_suite, create_shadow_trial, record_shadow_trial_result, reserve_shadow_trial,
)
from axis_evo.skill_binding import initialize_skill_binding_schema
from axis_evo.skill_card import SkillSource
from axis_evo.skill_evidence import inspect_skill_evidence
from axis_evo.skill_manager import SkillManager
from axis_evo.skill_storage import initialize_skill_schema
from axis_evo.skill_trust import (
    create_skill_comparison, create_trust_assessment, get_trust_assessment, inspect_skill_trust,
)
from axis_evo.skill_trust_storage import (
    TABLE_KEYS, TrustIntegrityError, digest, get_shadow_trial, initialize_skill_trust_schema,
)
from axis_evo.storage import append_event, connect_database, create_run


CORE = ('shadow_suites', 'shadow_cases', 'shadow_trial_intents', 'shadow_trial_results')
INITIALIZERS = (initialize_skill_schema, initialize_skill_binding_schema,
                initialize_skill_planning_schema, initialize_agent_episode_schema,
                initialize_checkpoint_schema, initialize_recovery_schema)


def previous(path):
    connection = connect_database(path)
    for initialize in INITIALIZERS:
        initialize(connection)
    return connection


def suite_definition(suite_id='suite_storage'):
    encode = lambda value: base64.b64encode(value).decode('ascii')
    task = {'schema_version': 1, 'task_id': 'inventory_storage', 'title': 'Replace quantity',
            'goal': 'Set the quantity to 20.', 'workspace': {'seed_dir': 'seed'},
            'acceptance': {'pytest': {'enabled': False, 'args': []},
                           'file_assertions': [{'path': 'inventory.txt', 'operator': 'equals', 'expected': '20'}]}}
    return {'suite_id': suite_id, 'suite_version': 1, 'cases': [
        {'case_id': 'replace', 'case_version': 1, 'task_spec': task,
         'initial_files': {'inventory.txt': encode(b'10')},
         'oracle': {'expected_files': {'inventory.txt': encode(b'20')},
                    'forbid_extra_files': True, 'preserve_unmentioned': True}}]}


def response(content='20'):
    plan = {'schema_version': 1, 'steps': [
        {'step_id': 'replace', 'tool_name': 'write_file',
         'arguments': {'path': 'inventory.txt', 'content': content}}]}
    return PlanningResponse(json.dumps(plan), 'storage_adapter', 'storage_model')


@pytest.fixture
def trust_context(tmp_path):
    path = tmp_path / 'trust.sqlite3'
    connection = previous(path)
    initialize_skill_trust_schema(connection)
    manager = SkillManager(connection)
    card = manager.create_version('storage.skill', name='Inventory', description='',
        instructions='Replace the exact quantity.', allowed_tools=['read_file', 'write_file', 'patch_file'])
    manager.promote(card.skill_id, card.skill_version, 'SHADOW')
    create_shadow_suite(connection, suite_definition())
    try:
        yield {'connection': connection, 'path': path, 'ref': card.ref}
    finally:
        connection.close()


def reserve(info, trial_id='storage_trial'):
    return reserve_shadow_trial(info['connection'], 'suite_storage', 'replace', info['ref'],
                                'storage_adapter', 'storage_model', trial_id=trial_id)


def completed(info, trial_id='storage_trial'):
    intent = reserve(info, trial_id)
    result = record_shadow_trial_result(info['connection'], trial_id, response())
    return intent, result


def rows(connection):
    return {table: [tuple(row) for row in connection.execute('SELECT * FROM main.' + table + ' ORDER BY 1')]
            for table in TABLE_KEYS}


def objects(connection):
    return [tuple(row) for row in connection.execute(
        "SELECT type,name,tbl_name,sql FROM main.sqlite_master WHERE name NOT LIKE 'sqlite_%' ORDER BY type,name")]


def raw_insert(connection, table, row, *, replace=False):
    names = tuple(row)
    connection.execute('INSERT ' + ('OR REPLACE ' if replace else '') + 'INTO main.' + table
                       + '(' + ','.join(names) + ') VALUES(' + ','.join('?' for _ in names) + ')', tuple(row.values()))


def changed_row(row, **changes):
    row = dict(row)
    value = json.loads(row['fact_json'])
    for key, item in changes.items():
        row[key] = value[key] = item
    row['fact_json'] = canonical_json_bytes(value).decode('utf-8')
    row['fact_sha256'] = digest(value)
    return row


def test_initializer_is_idempotent_preserves_old_schema_and_connection_settings(tmp_path):
    connection = previous(tmp_path / 'init.sqlite3')
    try:
        before = objects(connection)
        names = ('foreign_keys', 'journal_mode', 'synchronous', 'busy_timeout', 'recursive_triggers', 'query_only')
        settings = {name: connection.execute('PRAGMA ' + name).fetchone()[0] for name in names}
        initialize_skill_trust_schema(connection)
        installed = objects(connection)
        assert [row for row in installed if row[2] not in TABLE_KEYS] == before
        initialize_skill_trust_schema(connection)
        assert objects(connection) == installed
        assert settings == {name: connection.execute('PRAGMA ' + name).fetchone()[0] for name in names}
        assert not connection.in_transaction
    finally:
        connection.close()


@pytest.mark.parametrize('mode', ('missing_previous', 'foreign_keys_off', 'weak_previous', 'weak_new', 'query_only'))
def test_initializer_rejects_invalid_context_without_partial_installation(tmp_path, mode):
    connection = previous(tmp_path / 'invalid.sqlite3')
    try:
        if mode == 'missing_previous':
            connection.execute('DROP TABLE recovery_outcomes')
        elif mode == 'foreign_keys_off':
            connection.execute('PRAGMA foreign_keys=OFF')
        elif mode == 'weak_previous':
            connection.execute('DROP TRIGGER checkpoint_records_no_update')
        elif mode == 'weak_new':
            connection.execute('CREATE TABLE shadow_suites(weak TEXT)')
        else:
            connection.execute('PRAGMA query_only=ON')
        before = objects(connection)
        with pytest.raises((ValueError, sqlite3.Error)):
            initialize_skill_trust_schema(connection)
        assert objects(connection) == before and not connection.in_transaction
    finally:
        connection.close()


def test_initializer_real_ddl_failure_rolls_back_all_new_tables(tmp_path):
    connection = previous(tmp_path / 'ddl.sqlite3')
    try:
        before = objects(connection)
        def deny(action, name, value, database, source):
            return sqlite3.SQLITE_DENY if action == sqlite3.SQLITE_CREATE_TABLE and name == 'shadow_cases' else sqlite3.SQLITE_OK
        connection.set_authorizer(deny)
        try:
            with pytest.raises(sqlite3.Error):
                initialize_skill_trust_schema(connection)
        finally:
            connection.set_authorizer(None)
        assert objects(connection) == before and not connection.in_transaction
    finally:
        connection.close()


@pytest.mark.parametrize('kind', ('TOOL_INTENT', 'TOOL_RESULT'))
def test_initializer_requires_008_duplicate_history_audit(tmp_path, task_spec, kind):
    connection = previous(tmp_path / 'legacy.sqlite3')
    try:
        run = create_run(connection, task_spec, tmp_path, 'test')
        for _ in range(2):
            append_event(connection, run.run_id, kind, {}, tool_call_id='duplicate')
        before = objects(connection)
        history = [tuple(row) for row in connection.execute('SELECT * FROM events')]
        with pytest.raises(sqlite3.IntegrityError, match=kind):
            initialize_skill_trust_schema(connection)
        assert before == objects(connection)
        assert history == [tuple(row) for row in connection.execute('SELECT * FROM events')]
    finally:
        connection.close()


@pytest.mark.parametrize('table', tuple(TABLE_KEYS))
@pytest.mark.parametrize('kind', ('TABLE', 'VIEW'))
def test_temp_shadowing_rejected_by_initialization_and_read_apis(trust_context, table, kind):
    connection = trust_context['connection']
    reserve(trust_context)
    connection.execute('CREATE TEMP ' + kind + ' ' + table + ('(x)' if kind == 'TABLE' else ' AS SELECT 1 AS x'))
    with pytest.raises(ValueError):
        initialize_skill_trust_schema(connection)
    with pytest.raises(ValueError):
        get_shadow_trial(connection, 'storage_trial')
    assert not connection.in_transaction


def test_query_only_inspection_preserves_facts_and_does_not_apply_ddl(trust_context):
    connection = trust_context['connection']
    completed(trust_context)
    before = rows(connection), objects(connection)
    connection.execute('PRAGMA query_only=ON')
    writes = []
    def deny(action, name, value, database, source):
        if action in (sqlite3.SQLITE_INSERT, sqlite3.SQLITE_UPDATE, sqlite3.SQLITE_DELETE,
                      sqlite3.SQLITE_CREATE_TABLE, sqlite3.SQLITE_CREATE_TRIGGER):
            writes.append((action, name))
            return sqlite3.SQLITE_DENY
        return sqlite3.SQLITE_OK
    connection.set_authorizer(deny)
    try:
        report = get_shadow_trial(connection, 'storage_trial')
        assert report['outcome'] == 'SIMULATED_PASS'
    finally:
        connection.set_authorizer(None)
    assert not writes and not connection.in_transaction
    assert (rows(connection), objects(connection)) == before
    assert connection.execute('PRAGMA query_only').fetchone()[0] == 1


def test_all_available_apis_preserve_caller_owned_transaction(trust_context):
    connection = trust_context['connection']
    reserve(trust_context)
    class Adapter:
        adapter_name = 'storage_adapter'
        model_id = 'storage_model'
        calls = 0
        def plan(self, request):
            self.calls += 1
            return response()
    adapter = Adapter()
    connection.execute('BEGIN')
    connection.execute('CREATE TABLE caller_marker(value)')
    connection.execute('INSERT INTO caller_marker VALUES(7)')
    operations = [lambda: initialize_skill_trust_schema(connection),
                  lambda: create_shadow_suite(connection, suite_definition('other')),
                  lambda: reserve(trust_context, 'other'),
                  lambda: record_shadow_trial_result(connection, 'storage_trial', response()),
                  lambda: get_shadow_trial(connection, 'storage_trial'),
                  lambda: create_shadow_trial(connection, 'suite_storage', 'replace', trust_context['ref'], adapter)]
    try:
        for operation in operations:
            with pytest.raises(ValueError):
                operation()
            assert connection.in_transaction
            assert connection.execute('SELECT value FROM caller_marker').fetchone()[0] == 7
        assert adapter.calls == 0
    finally:
        connection.rollback()


@pytest.mark.parametrize('table', CORE)
@pytest.mark.parametrize('operation', ('UPDATE', 'DELETE', 'REPLACE', 'DUPLICATE'))
def test_committed_core_facts_are_append_only(trust_context, table, operation):
    connection = trust_context['connection']
    completed(trust_context)
    before = rows(connection)
    assert before[table]
    key = TABLE_KEYS[table]
    with pytest.raises(sqlite3.IntegrityError):
        if operation == 'UPDATE':
            connection.execute('UPDATE main.' + table + ' SET ' + key + '=' + key)
        elif operation == 'DELETE':
            connection.execute('DELETE FROM main.' + table)
        else:
            connection.execute('INSERT ' + ('OR REPLACE ' if operation == 'REPLACE' else '')
                               + 'INTO main.' + table + ' SELECT * FROM main.' + table)
    assert rows(connection) == before


@pytest.mark.parametrize('table', CORE)
def test_core_primary_id_cannot_be_null(trust_context, table):
    connection = trust_context['connection']
    completed(trust_context)
    row = connection.execute('SELECT * FROM main.' + table).fetchone()
    updates = {TABLE_KEYS[table]: None}
    if table == 'shadow_cases':
        updates['case_id'] = 'different_case'
    if table == 'shadow_trial_results':
        updates['result_id'] = 'different_result'
    with pytest.raises(sqlite3.IntegrityError):
        raw_insert(connection, table, changed_row(row, **updates))


@pytest.mark.parametrize('table', CORE)
def test_missing_json_identity_is_rejected_even_with_rehashed_fact(trust_context, table):
    connection = trust_context['connection']
    completed(trust_context)
    row = dict(connection.execute('SELECT * FROM main.' + table).fetchone())
    key = TABLE_KEYS[table]
    if table == 'shadow_trial_results':
        reserve(trust_context, 'new_trial')
        row = changed_row(row, trial_id='new_trial', result_id='new_result')
    elif table == 'shadow_cases':
        row = changed_row(row, case_key='new_key', case_id='new_case')
    else:
        row[key] = 'new_identity'
    value = json.loads(row['fact_json'])
    value.pop(key)
    row['fact_json'] = canonical_json_bytes(value).decode('utf-8')
    row['fact_sha256'] = digest(value)
    with pytest.raises(sqlite3.IntegrityError):
        raw_insert(connection, table, row)


def test_case_secondary_unique_cannot_replace_existing_identity(trust_context):
    connection = trust_context['connection']
    row = connection.execute('SELECT * FROM shadow_cases').fetchone()
    before = rows(connection)
    with pytest.raises(sqlite3.IntegrityError):
        raw_insert(connection, 'shadow_cases', changed_row(row, case_key='different_key'), replace=True)
    assert rows(connection) == before


def test_result_secondary_unique_cannot_replace_another_trial_result(trust_context):
    connection = trust_context['connection']
    completed(trust_context)
    reserve(trust_context, 'other_trial')
    row = connection.execute('SELECT * FROM shadow_trial_results').fetchone()
    before = rows(connection)
    with pytest.raises(sqlite3.IntegrityError):
        raw_insert(connection, 'shadow_trial_results', changed_row(row, trial_id='other_trial'), replace=True)
    assert rows(connection) == before


def test_duplicate_trial_or_result_never_reuses_the_reserved_identity(trust_context):
    connection = trust_context['connection']
    completed(trust_context)
    before = rows(connection)
    with pytest.raises(sqlite3.IntegrityError):
        reserve(trust_context)
    with pytest.raises(sqlite3.IntegrityError):
        record_shadow_trial_result(connection, 'storage_trial', response())
    assert rows(connection) == before and not connection.in_transaction


@pytest.mark.parametrize('table', CORE)
@pytest.mark.parametrize('failure', ('ABORT', 'IGNORE'))
def test_real_insert_trigger_failure_rolls_back_publication(trust_context, table, failure):
    connection = trust_context['connection']
    if table == 'shadow_trial_results':
        reserve(trust_context)
    before = rows(connection)
    message = ", 'injected publication failure'" if failure == 'ABORT' else ''
    connection.execute('CREATE TEMP TRIGGER reject_publication BEFORE INSERT ON main.' + table
                       + ' BEGIN SELECT RAISE(' + failure + message + '); END')
    operation = (lambda: create_shadow_suite(connection, suite_definition('failing_suite'))) if table in CORE[:2] else (
        (lambda: reserve(trust_context)) if table == 'shadow_trial_intents' else
        (lambda: record_shadow_trial_result(connection, 'storage_trial', response())))
    with pytest.raises((ValueError, sqlite3.Error)):
        operation()
    assert not connection.in_transaction and rows(connection) == before


@pytest.mark.parametrize('table', CORE)
def test_real_commit_denial_rolls_back_publication(trust_context, table):
    connection = trust_context['connection']
    if table == 'shadow_trial_results':
        reserve(trust_context)
    before = rows(connection)
    inserted = False
    def deny(action, name, value, database, source):
        nonlocal inserted
        if action == sqlite3.SQLITE_INSERT and name == table:
            inserted = True
        if inserted and action == sqlite3.SQLITE_TRANSACTION and name == 'COMMIT':
            return sqlite3.SQLITE_DENY
        return sqlite3.SQLITE_OK
    operation = (lambda: create_shadow_suite(connection, suite_definition('denied_suite'))) if table in CORE[:2] else (
        (lambda: reserve(trust_context)) if table == 'shadow_trial_intents' else
        (lambda: record_shadow_trial_result(connection, 'storage_trial', response())))
    connection.set_authorizer(deny)
    try:
        with pytest.raises(sqlite3.Error):
            operation()
    finally:
        connection.set_authorizer(None)
    assert not connection.in_transaction and rows(connection) == before


def test_two_independent_result_writers_publish_exactly_one_result(trust_context):
    connection = trust_context['connection']
    reserve(trust_context)
    barrier = Barrier(2)
    def publish():
        writer = connect_database(trust_context['path'])
        try:
            barrier.wait(timeout=10)
            try:
                return 'published', record_shadow_trial_result(writer, 'storage_trial', response()).fact_sha256
            except sqlite3.IntegrityError as error:
                return 'rejected', str(error)
        finally:
            writer.close()
    with ThreadPoolExecutor(max_workers=2) as pool:
        outcomes = list(pool.map(lambda _: publish(), range(2)))
    assert sorted(outcome[0] for outcome in outcomes) == ['published', 'rejected']
    assert connection.execute('SELECT COUNT(*) FROM shadow_trial_results').fetchone()[0] == 1
    assert get_shadow_trial(connection, 'storage_trial')['outcome'] == 'SIMULATED_PASS'


@pytest.mark.parametrize('field,value', (('case_key', 'missing_case'), ('skill_version', 999)))
def test_trial_exact_case_and_skill_foreign_keys(trust_context, field, value):
    connection = trust_context['connection']
    reserve(trust_context)
    row = connection.execute('SELECT * FROM shadow_trial_intents').fetchone()
    with pytest.raises(sqlite3.IntegrityError):
        raw_insert(connection, 'shadow_trial_intents', changed_row(row, trial_id='foreign_trial', **{field: value}))


def corrupt_rehashed_fact(connection, table, identity, mutate):
    key = TABLE_KEYS[table]
    row = connection.execute('SELECT * FROM main.' + table + ' WHERE ' + key + '=?', (identity,)).fetchone()
    value = json.loads(row['fact_json'])
    mutate(value)
    trigger = table + '_no_update'
    ddl = connection.execute('SELECT sql FROM main.sqlite_master WHERE name=?', (trigger,)).fetchone()[0]
    connection.execute('DROP TRIGGER ' + trigger)
    try:
        connection.execute('UPDATE main.' + table + ' SET fact_json=?,fact_sha256=? WHERE ' + key + '=?',
                           (canonical_json_bytes(value).decode('utf-8'), digest(value), identity))
    finally:
        connection.execute(ddl)


def test_rehashed_false_result_claim_is_rejected_by_semantic_recomputation(trust_context):
    connection = trust_context['connection']
    completed(trust_context)
    corrupt_rehashed_fact(connection, 'shadow_trial_results', 'storage_trial',
                          lambda value: value['evaluation'].update(outcome='SIMULATED_FAILURE'))
    with pytest.raises(TrustIntegrityError):
        get_shadow_trial(connection, 'storage_trial')


def test_rehashed_oracle_change_breaks_the_pinned_suite_manifest(trust_context):
    connection = trust_context['connection']
    reserve(trust_context)
    case_key = connection.execute('SELECT case_key FROM shadow_cases').fetchone()[0]
    def mutate(value):
        value['oracle']['expected_files']['inventory.txt'] = base64.b64encode(b'21').decode('ascii')
        value['hidden_oracle_sha256'] = digest(value['oracle'])
    corrupt_rehashed_fact(connection, 'shadow_cases', case_key, mutate)
    with pytest.raises(TrustIntegrityError):
        get_shadow_trial(connection, 'storage_trial')


TRUST_TABLES = ('skill_comparisons', 'skill_trust_assessments', 'skill_trust_evidence_refs')


@pytest.fixture
def paired_context(trust_context):
    connection = trust_context['connection']
    manager = SkillManager(connection)
    reference = trust_context['ref']
    manager.promote(reference.skill_id, reference.skill_version, 'TRUSTED')
    candidate = manager.create_version(reference.skill_id, name='Inventory', description='',
        instructions='Revised quantity replacement.', allowed_tools=['read_file', 'write_file', 'patch_file'],
        source=SkillSource('DERIVED', reference)).ref
    manager.promote(candidate.skill_id, candidate.skill_version, 'SHADOW')
    for ref, trial_id, content in ((reference, 'reference_trial', '20'), (candidate, 'candidate_trial', '21')):
        reserve_shadow_trial(connection, 'suite_storage', 'replace', ref,
                             'storage_adapter', 'storage_model', trial_id=trial_id)
        record_shadow_trial_result(connection, trial_id, response(content))
    return {**trust_context, 'reference': reference, 'candidate': candidate,
            'pairs': [{'case_id': 'replace', 'reference_trial_id': 'reference_trial',
                       'candidate_trial_id': 'candidate_trial'}]}


def comparison(info):
    return create_skill_comparison(info['connection'], info['reference'], info['candidate'],
                                   'suite_storage', trial_pairs=info['pairs'])


def assessment(info, compared=None):
    compared = comparison(info) if compared is None else compared
    return create_trust_assessment(info['connection'], info['candidate'], evidence_refs=[],
                                   comparison_id=compared.data['comparison_id'])


def test_real_pair_and_assessment_publish_exact_metrics_and_refs(paired_context):
    connection = paired_context['connection']
    compared = comparison(paired_context)
    evaluated = assessment(paired_context, compared)
    metrics = compared.data['evaluation']['metrics']
    assert metrics['eligible_cases'] == metrics['paired_regression_count'] == 1
    assert metrics['oracle_trial_count'] == metrics['trial_count'] == 2
    assert metrics['oracle_verified_success_rate'] == {'numerator': 1, 'denominator': 2}
    assert evaluated.data['recommendation'] == 'REGRESSION_OBSERVED'
    assert evaluated.data['history']['denominators'] == {
        'historical_runs': 0, 'recovery_lineages': 0, 'business_tasks': 0,
        'verified_business_task_successes': 0}
    assert len(evaluated.data['evidence_refs']) == 1
    assert evaluated.data['evidence_refs'][0]['evidence_sha256'] == compared.fact_sha256
    assert get_trust_assessment(connection, evaluated.data['assessment_id']) == evaluated


@pytest.mark.parametrize('table', TRUST_TABLES)
@pytest.mark.parametrize('operation', ('UPDATE', 'DELETE', 'REPLACE', 'DUPLICATE'))
def test_three_trust_tables_are_append_only(paired_context, table, operation):
    connection = paired_context['connection']
    assessment(paired_context)
    before = rows(connection)
    row = connection.execute('SELECT * FROM main.' + table).fetchone()
    with pytest.raises(sqlite3.IntegrityError):
        if operation == 'UPDATE':
            connection.execute('UPDATE main.' + table + ' SET fact_sha256=fact_sha256')
        elif operation == 'DELETE':
            connection.execute('DELETE FROM main.' + table)
        else:
            raw_insert(connection, table, dict(row), replace=operation == 'REPLACE')
    assert rows(connection) == before


@pytest.mark.parametrize('table', TRUST_TABLES)
def test_three_trust_primary_keys_cannot_be_null(paired_context, table):
    connection = paired_context['connection']
    assessment(paired_context)
    row = connection.execute('SELECT * FROM main.' + table).fetchone()
    changes = {TABLE_KEYS[table]: None}
    if table == 'skill_trust_evidence_refs':
        changes['ordinal'] = 1
    with pytest.raises(sqlite3.IntegrityError):
        raw_insert(connection, table, changed_row(row, **changes))


def test_evidence_secondary_unique_cannot_replace_an_existing_reference(paired_context):
    connection = paired_context['connection']
    assessment(paired_context)
    row = connection.execute('SELECT * FROM main.skill_trust_evidence_refs').fetchone()
    before = rows(connection)
    assert connection.execute('PRAGMA recursive_triggers').fetchone()[0] == 0
    with pytest.raises(sqlite3.IntegrityError):
        raw_insert(connection, 'skill_trust_evidence_refs', changed_row(row, ref_id='foreign_ref'), replace=True)
    assert rows(connection) == before


@pytest.mark.parametrize('table', TRUST_TABLES)
@pytest.mark.parametrize('failure', ('ABORT', 'IGNORE', 'COMMIT_DENIED'))
def test_trust_publication_rolls_back_real_sql_failures(paired_context, table, failure):
    connection = paired_context['connection']
    compared = comparison(paired_context) if table != 'skill_comparisons' else None
    before = rows(connection)
    inserted = False
    def deny(action, name, value, database, source):
        nonlocal inserted
        if action == sqlite3.SQLITE_INSERT and name == table:
            inserted = True
        if inserted and action == sqlite3.SQLITE_TRANSACTION and name == 'COMMIT':
            return sqlite3.SQLITE_DENY
        return sqlite3.SQLITE_OK
    if failure == 'COMMIT_DENIED':
        connection.set_authorizer(deny)
    else:
        message = ", 'injected trust publication failure'" if failure == 'ABORT' else ''
        connection.execute('CREATE TEMP TRIGGER reject_trust_publication BEFORE INSERT ON main.' + table
                           + ' BEGIN SELECT RAISE(' + failure + message + '); END')
    try:
        with pytest.raises((ValueError, sqlite3.Error)):
            comparison(paired_context) if table == 'skill_comparisons' else assessment(paired_context, compared)
    finally:
        connection.set_authorizer(None)
    assert not connection.in_transaction and rows(connection) == before


def test_trust_reads_work_under_query_only_without_writes(paired_context):
    connection = paired_context['connection']
    fact = assessment(paired_context)
    before = rows(connection), objects(connection)
    connection.execute('PRAGMA query_only=ON')
    denied = []
    write_actions = {sqlite3.SQLITE_INSERT, sqlite3.SQLITE_UPDATE, sqlite3.SQLITE_DELETE,
                     sqlite3.SQLITE_CREATE_TABLE, sqlite3.SQLITE_CREATE_TRIGGER, sqlite3.SQLITE_DROP_TRIGGER}
    def read_only(action, name, value, database, source):
        if action in write_actions:
            denied.append((action, name))
            return sqlite3.SQLITE_DENY
        return sqlite3.SQLITE_OK
    connection.set_authorizer(read_only)
    try:
        assert get_trust_assessment(connection, fact.data['assessment_id']) == fact
        report = inspect_skill_trust(connection, paired_context['candidate'], assessment_id=fact.data['assessment_id'])
        assert report['recommendation'] == 'REGRESSION_OBSERVED' and not report['integrity_issues']
        assert not denied
    finally:
        connection.set_authorizer(None)
    assert (rows(connection), objects(connection)) == before and not connection.in_transaction


@pytest.mark.parametrize('operation', ('comparison', 'assessment', 'get', 'inspect'))
def test_trust_apis_reject_caller_transaction_without_touching_it(paired_context, operation):
    connection = paired_context['connection']
    fact = assessment(paired_context)
    before = rows(connection)
    connection.execute('CREATE TEMP TABLE trust_caller_marker(value INTEGER)')
    connection.execute('BEGIN')
    connection.execute('INSERT INTO trust_caller_marker VALUES(7)')
    calls = {'comparison': lambda: comparison(paired_context),
             'assessment': lambda: create_trust_assessment(connection, paired_context['candidate'], evidence_refs=[]),
             'get': lambda: get_trust_assessment(connection, fact.data['assessment_id']),
             'inspect': lambda: inspect_skill_trust(connection, paired_context['candidate'])}
    with pytest.raises(ValueError):
        calls[operation]()
    assert connection.in_transaction
    assert connection.execute('SELECT value FROM trust_caller_marker').fetchone()[0] == 7
    assert rows(connection) == before
    connection.rollback()


def test_foreign_comparison_and_report_cannot_support_another_exact_version(paired_context):
    connection = paired_context['connection']
    compared = comparison(paired_context)
    foreign_report = inspect_skill_evidence(connection, paired_context['reference'], run_ids=[])
    before = rows(connection)
    with pytest.raises(TrustIntegrityError):
        create_trust_assessment(connection, paired_context['reference'], evidence_refs=[],
                                comparison_id=compared.data['comparison_id'])
    with pytest.raises(TrustIntegrityError):
        create_trust_assessment(connection, paired_context['candidate'], evidence_refs=foreign_report)
    assert rows(connection) == before


@pytest.mark.parametrize('change', ('foreign_trial', 'different_adapter', 'missing_case', 'duplicate_case'))
def test_comparison_requires_exact_closed_and_paired_conditions(paired_context, change):
    connection = paired_context['connection']
    pairs = deepcopy(paired_context['pairs'])
    if change == 'foreign_trial':
        pairs[0]['candidate_trial_id'] = 'reference_trial'
    elif change == 'different_adapter':
        reserve_shadow_trial(connection, 'suite_storage', 'replace', paired_context['candidate'],
                             'another_adapter', 'storage_model', trial_id='other_adapter_trial')
        record_shadow_trial_result(connection, 'other_adapter_trial', response())
        pairs[0]['candidate_trial_id'] = 'other_adapter_trial'
    elif change == 'missing_case':
        pairs = []
    else:
        pairs *= 2
    before = rows(connection)
    with pytest.raises(TrustIntegrityError):
        create_skill_comparison(connection, paired_context['reference'], paired_context['candidate'],
                                'suite_storage', trial_pairs=pairs)
    assert rows(connection) == before


@pytest.mark.parametrize('table', TRUST_TABLES)
def test_rehashed_trust_semantic_corruption_is_rejected(paired_context, table):
    connection = paired_context['connection']
    fact = assessment(paired_context)
    aid = fact.data['assessment_id']
    if table == 'skill_comparisons':
        identity = fact.data['comparison_id']
        mutate = lambda value: value['evaluation']['metrics'].update(paired_regression_count=0)
    elif table == 'skill_trust_assessments':
        identity = aid
        mutate = lambda value: value.update(recommendation='NO_REGRESSION_OBSERVED')
    else:
        identity = fact.data['evidence_refs'][0]['ref_id']
        mutate = lambda value: value.update(evidence_sha256='0' * 64)
    corrupt_rehashed_fact(connection, table, identity, mutate)
    with pytest.raises(TrustIntegrityError):
        get_trust_assessment(connection, aid)
    report = inspect_skill_trust(connection, paired_context['candidate'], assessment_id=aid)
    assert report['recommendation'] == 'INTEGRITY_BLOCKED' and report['integrity_issues']


@pytest.mark.parametrize('field', ('denominators', 'integrity_issues', 'runs', 'recovery_lineages', 'attribution', 'card_sha256'))
def test_rehashed_assessment_history_is_rederived_from_fixed_raw_evidence(paired_context, field):
    connection = paired_context['connection']
    fact = assessment(paired_context)
    def mutate(value):
        history = value['history']
        if field == 'denominators':
            history[field]['business_tasks'] = 99
        elif field == 'attribution':
            history[field] = 'SKILL_DEFECT'
        elif field == 'card_sha256':
            history[field] = '0' * 64
        else:
            history[field] = [{'invented': True}]
    corrupt_rehashed_fact(connection, 'skill_trust_assessments', fact.data['assessment_id'], mutate)
    with pytest.raises(TrustIntegrityError):
        get_trust_assessment(connection, fact.data['assessment_id'])


def test_extra_evidence_row_is_rejected_against_closed_assessment_manifest(paired_context):
    connection = paired_context['connection']
    fact = assessment(paired_context)
    row = connection.execute('SELECT * FROM main.skill_trust_evidence_refs').fetchone()
    before = rows(connection)
    with pytest.raises(sqlite3.IntegrityError):
        raw_insert(connection, 'skill_trust_evidence_refs', changed_row(row, ref_id='extra_reference', ordinal=1))
    assert rows(connection) == before
    assert get_trust_assessment(connection, fact.data['assessment_id']) == fact


def test_evidence_identity_guard_rejects_foreign_skill_version(paired_context):
    connection = paired_context['connection']
    assessment(paired_context)
    row = connection.execute('SELECT * FROM main.skill_trust_evidence_refs').fetchone()
    before = rows(connection)
    with pytest.raises(sqlite3.IntegrityError):
        raw_insert(connection, 'skill_trust_evidence_refs', changed_row(row, ref_id='foreign_reference',
            ordinal=1, skill_version=paired_context['reference'].skill_version))
    assert rows(connection) == before


def test_later_legal_lifecycle_progress_preserves_historical_assessment(paired_context):
    connection = paired_context['connection']
    fact = assessment(paired_context)
    candidate = paired_context['candidate']
    SkillManager(connection).promote(candidate.skill_id, candidate.skill_version, 'TRUSTED')
    assert get_trust_assessment(connection, fact.data['assessment_id']) == fact
    report = inspect_skill_trust(connection, candidate, assessment_id=fact.data['assessment_id'])
    assert report['recommendation'] == 'REGRESSION_OBSERVED'
    assert report['freshness'] == 'NEW_EVIDENCE_AVAILABLE' and not report['integrity_issues']


@pytest.mark.parametrize('table', TRUST_TABLES)
def test_missing_json_trust_identity_cannot_pass_null_check(paired_context, table):
    connection = paired_context['connection']
    assessment(paired_context)
    row = dict(connection.execute('SELECT * FROM main.' + table).fetchone())
    key = TABLE_KEYS[table]
    row[key] = 'new_missing_identity'
    if table == 'skill_trust_evidence_refs':
        row['ordinal'] = 1
    value = json.loads(row['fact_json'])
    value.pop(key)
    if table == 'skill_trust_evidence_refs':
        value['ordinal'] = 1
    row['fact_json'] = canonical_json_bytes(value).decode('utf-8')
    row['fact_sha256'] = digest(value)
    with pytest.raises(sqlite3.IntegrityError):
        raw_insert(connection, table, row)


@pytest.mark.parametrize('operation', ('comparison', 'assessment'))
def test_query_only_rejects_trust_writes_without_partial_facts(paired_context, operation):
    connection = paired_context['connection']
    compared = comparison(paired_context)
    before = rows(connection)
    connection.execute('PRAGMA query_only=ON')
    with pytest.raises((ValueError, sqlite3.Error)):
        comparison(paired_context) if operation == 'comparison' else assessment(paired_context, compared)
    assert rows(connection) == before and not connection.in_transaction


def test_two_independent_assessment_writers_publish_complete_private_manifests(paired_context):
    connection = paired_context['connection']
    compared = comparison(paired_context)
    comparison_id = compared.data['comparison_id']
    barrier = Barrier(2)
    def publish():
        writer = connect_database(paired_context['path'])
        try:
            barrier.wait(timeout=10)
            fact = create_trust_assessment(writer, paired_context['candidate'], evidence_refs=[],
                                           comparison_id=comparison_id)
            return fact.data['assessment_id']
        finally:
            writer.close()
    with ThreadPoolExecutor(max_workers=2) as pool:
        ids = list(pool.map(lambda _: publish(), range(2)))
    assert len(set(ids)) == 2
    assert connection.execute('SELECT COUNT(*) FROM skill_trust_assessments').fetchone()[0] == 2
    assert connection.execute('SELECT COUNT(*) FROM skill_trust_evidence_refs').fetchone()[0] == 2
    for aid in ids:
        fact = get_trust_assessment(connection, aid)
        assert fact.data['evidence_refs'][0]['assessment_id'] == aid
        assert fact.data['evidence_refs'][0]['evidence_sha256'] == compared.fact_sha256
