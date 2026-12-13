"""Private SQL, transaction ownership and concurrency tests for migration 010."""

from concurrent.futures import ThreadPoolExecutor
import json
from pathlib import Path
import sqlite3
import sys
from threading import Barrier, Event

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from fixtures import evolution_support as support

from axis_evo import skill_evolution as evolution
from axis_evo.agent_episode_storage import initialize_agent_episode_schema
from axis_evo.checkpoint_storage import initialize_checkpoint_schema
from axis_evo.hashing import canonical_json_bytes
from axis_evo.planning_provenance import initialize_skill_planning_schema
from axis_evo.recovery_storage import initialize_recovery_schema
from axis_evo.skill_binding import initialize_skill_binding_schema
from axis_evo.skill_card import SkillSource
from axis_evo.skill_manager import SkillManager
from axis_evo.skill_storage import initialize_skill_schema
from axis_evo.skill_trust_storage import digest, initialize_skill_trust_schema
from axis_evo.storage import connect_database


TABLE_KEYS = {
    'evolution_governance': 'governance_id',
    'evolution_cases': 'case_id',
    'skill_revision_intents': 'revision_id',
    'skill_revision_proposals': 'revision_id',
    'skill_revision_approvals': 'revision_id',
    'skill_evolution_candidates': 'revision_id',
    'skill_promotion_proposals': 'proposal_id',
    'skill_promotion_approvals': 'proposal_id',
    'skill_promotion_receipts': 'proposal_id',
    'skill_activation_proposals': 'activation_id',
    'skill_activation_approvals': 'activation_id',
    'skill_activation_events': 'activation_id',
}
PREVIOUS_INITIALIZERS = (
    initialize_skill_schema, initialize_skill_binding_schema,
    initialize_skill_planning_schema, initialize_agent_episode_schema,
    initialize_checkpoint_schema, initialize_recovery_schema,
    initialize_skill_trust_schema,
)
ERRORS = (ValueError, sqlite3.Error)


def previous(path, *, trust=True):
    connection = connect_database(path)
    for initialize in PREVIOUS_INITIALIZERS if trust else PREVIOUS_INITIALIZERS[:-1]:
        initialize(connection)
    return connection


def objects(connection):
    return [tuple(row) for row in connection.execute(
        "SELECT type,name,tbl_name,sql FROM main.sqlite_master "
        "WHERE name NOT LIKE 'sqlite_%' ORDER BY type,name")]


def settings(connection):
    names = ('foreign_keys', 'journal_mode', 'synchronous', 'busy_timeout',
             'recursive_triggers', 'query_only')
    return {name: connection.execute('PRAGMA ' + name).fetchone()[0] for name in names}


def reopen(path):
    connection = sqlite3.connect(path, timeout=5, isolation_level=None)
    connection.row_factory = sqlite3.Row
    connection.execute('PRAGMA foreign_keys=ON')
    return connection


def promoted(path):
    info = support.qualified(path)
    connection, proposal = info['connection'], info['promotion']
    evolution.approve_skill_promotion(connection, proposal.data['proposal_id'], proposal.fact_sha256)
    info['promotion_event'] = evolution.promote_evaluated_skill(
        connection, proposal.data['proposal_id'], proposal.fact_sha256)
    return info


def activation_proposal(info):
    return evolution.propose_skill_activation(info['connection'], info['card'].ref,
                                              expected_previous_event_id=None)


@pytest.fixture(scope='module')
def populated(tmp_path_factory):
    # These consumers attempt only rejected SQL and verify an unchanged raw
    # snapshot. One complete immutable history is safe to share between them.
    info = promoted(tmp_path_factory.mktemp('immutable_evolution'))
    connection = info['connection']
    proposal = activation_proposal(info)
    evolution.approve_skill_activation(connection, proposal.data['activation_id'], proposal.fact_sha256)
    evolution.activate_approved_skill(connection, proposal.data['activation_id'], proposal.fact_sha256)
    try:
        yield info
    finally:
        connection.close()


def test_initializer_is_atomic_idempotent_and_preserves_every_old_object(tmp_path):
    connection = previous(tmp_path / 'initialize.sqlite3')
    try:
        before, pragmas = objects(connection), settings(connection)
        evolution.initialize_skill_evolution_schema(connection)
        installed = objects(connection)
        assert [row for row in installed if row[2] not in TABLE_KEYS] == before
        assert {row[1] for row in installed if row[0] == 'table' and row[1] in TABLE_KEYS} == set(TABLE_KEYS)
        assert all(row[2] in TABLE_KEYS for row in installed if row not in before)
        evolution.initialize_skill_evolution_schema(connection)
        assert objects(connection) == installed
        assert settings(connection) == pragmas
        assert not connection.in_transaction
        # Existing exact-DDL guards must still accept all frozen predecessors.
        from axis_evo.skill_trust_storage import _guard_schema
        _guard_schema(connection)
    finally:
        connection.close()


@pytest.mark.parametrize('mode', ('missing_009', 'foreign_keys_off', 'weak_009', 'weak_010', 'query_only'))
def test_initializer_rejects_bad_context_without_partial_objects(tmp_path, mode):
    connection = previous(tmp_path / 'invalid.sqlite3', trust=mode != 'missing_009')
    try:
        if mode == 'foreign_keys_off':
            connection.execute('PRAGMA foreign_keys=OFF')
        elif mode == 'weak_009':
            connection.execute('DROP TRIGGER shadow_suites_no_update')
        elif mode == 'weak_010':
            connection.execute('CREATE TABLE evolution_cases(weak TEXT)')
        elif mode == 'query_only':
            connection.execute('PRAGMA query_only=ON')
        before, pragmas = objects(connection), settings(connection)
        with pytest.raises(ERRORS):
            evolution.initialize_skill_evolution_schema(connection)
        assert objects(connection) == before
        assert settings(connection) == pragmas
        assert not connection.in_transaction
    finally:
        connection.close()


@pytest.mark.parametrize('failure', ('ddl', 'commit'))
def test_real_initializer_sql_failure_rolls_back_every_new_object(tmp_path, failure):
    connection = previous(tmp_path / 'init_failure.sqlite3')
    try:
        before, pragmas = objects(connection), settings(connection)
        observed = []
        def deny(action, name, value, database, source):
            if (failure == 'ddl' and action == sqlite3.SQLITE_CREATE_TABLE
                    and name == 'skill_revision_proposals') or (
                    failure == 'commit' and action == sqlite3.SQLITE_TRANSACTION and name == 'COMMIT'):
                observed.append((action, name))
                return sqlite3.SQLITE_DENY
            return sqlite3.SQLITE_OK
        connection.set_authorizer(deny)
        try:
            with pytest.raises(sqlite3.Error):
                evolution.initialize_skill_evolution_schema(connection)
        finally:
            connection.set_authorizer(None)
        assert observed
        assert objects(connection) == before
        assert settings(connection) == pragmas
        assert not connection.in_transaction
        evolution.initialize_skill_evolution_schema(connection)
    finally:
        connection.close()


@pytest.mark.parametrize('table', tuple(TABLE_KEYS))
@pytest.mark.parametrize('kind', ('TABLE', 'VIEW'))
def test_all_010_temp_names_are_rejected_without_mutation(tmp_path, table, kind):
    connection = previous(tmp_path / 'temp.sqlite3')
    try:
        evolution.initialize_skill_evolution_schema(connection)
        connection.execute('CREATE TEMP ' + kind + ' ' + table
                           + ('(x)' if kind == 'TABLE' else ' AS SELECT 1 AS x'))
        before, pragmas = support.facts(connection), settings(connection)
        with pytest.raises(ERRORS):
            evolution.initialize_skill_evolution_schema(connection)
        assert support.facts(connection) == before
        assert settings(connection) == pragmas
        assert not connection.in_transaction
    finally:
        connection.close()


@pytest.mark.parametrize('table', tuple(TABLE_KEYS))
def test_partial_010_never_silently_falls_back_to_legacy_promotion(tmp_path, table):
    connection = previous(tmp_path / 'partial.sqlite3')
    try:
        manager = SkillManager(connection)
        card = manager.create_version('partial.guard', name='Guard', description='',
                                      instructions='Read a file.', allowed_tools=['read_file'])
        manager.promote(card.skill_id, card.skill_version, 'SHADOW')
        connection.execute('CREATE TABLE ' + table + '(weak TEXT)')
        before = support.facts(connection)
        with pytest.raises(ERRORS):
            manager.promote(card.skill_id, card.skill_version, 'TRUSTED')
        assert support.facts(connection) == before
        assert manager.get_current_state(card.skill_id, card.skill_version) == 'SHADOW'
        assert not connection.in_transaction
    finally:
        connection.close()


def test_uppercase_partial_schema_is_not_mistaken_for_absent_010(tmp_path):
    connection = previous(tmp_path / 'uppercase.sqlite3')
    try:
        manager = SkillManager(connection)
        card = manager.create_version('uppercase.guard', name='Guard', description='',
                                      instructions='Read a file.', allowed_tools=['read_file'])
        manager.promote(card.skill_id, card.skill_version, 'SHADOW')
        connection.execute('CREATE TABLE EVOLUTION_CASES(weak TEXT)')
        before = support.facts(connection)
        with pytest.raises(ERRORS):
            manager.promote(card.skill_id, card.skill_version, 'TRUSTED')
        assert support.facts(connection) == before
        assert manager.get_current_state(card.skill_id, card.skill_version) == 'SHADOW'
    finally:
        connection.close()


@pytest.mark.parametrize('table', tuple(TABLE_KEYS))
@pytest.mark.parametrize('operation', ('UPDATE', 'DELETE', 'REPLACE', 'DUPLICATE'))
def test_every_committed_010_fact_is_immutable(populated, table, operation):
    connection = populated['connection']
    before = support.facts(connection)
    assert before[table], 'The complete evolution fixture must populate every independent fact table'
    with pytest.raises(sqlite3.IntegrityError):
        if operation == 'UPDATE':
            connection.execute('UPDATE main.' + table + ' SET fact_json=fact_json')
        elif operation == 'DELETE':
            connection.execute('DELETE FROM main.' + table)
        else:
            connection.execute('INSERT ' + ('OR REPLACE ' if operation == 'REPLACE' else '')
                               + 'INTO main.' + table + ' SELECT * FROM main.' + table)
    assert support.facts(connection) == before
    assert not connection.in_transaction


@pytest.mark.parametrize('table', tuple(TABLE_KEYS))
def test_each_010_primary_identity_is_explicitly_nonnullable(populated, table):
    connection = populated['connection']
    columns = {row['name']: dict(row) for row in connection.execute('PRAGMA main.table_info(' + table + ')')}
    assert columns[TABLE_KEYS[table]]['notnull'] == 1


def _raw_insert(connection, table, row, *, replace=False):
    names = tuple(row)
    connection.execute('INSERT ' + ('OR REPLACE ' if replace else '') + 'INTO main.' + table
                       + '(' + ','.join(names) + ') VALUES(' + ','.join('?' for _ in names) + ')',
                       tuple(row.values()))


def _changed(row, **changes):
    row = dict(row)
    fact = json.loads(row['fact_json'])
    for key, value in changes.items():
        row[key] = fact[key] = value
    row['fact_json'] = canonical_json_bytes(fact).decode('utf-8')
    row['fact_sha256'] = digest(fact)
    return row


@pytest.fixture(scope='module')
def replacement_context(tmp_path_factory):
    info = support.qualified(tmp_path_factory.mktemp('alternate_unique_evolution'))
    connection, first = info['connection'], info['promotion']
    second = evolution.propose_skill_promotion(connection, info['case'].data['case_id'], info['card'].ref,
        info['assessment'].data['assessment_id'], gate_policy_id=support.POLICY_ID)
    for proposal in (first, second):
        evolution.approve_skill_promotion(connection, proposal.data['proposal_id'], proposal.fact_sha256)
    evolution.promote_evaluated_skill(connection, first.data['proposal_id'], first.fact_sha256)
    activations = [activation_proposal(info), activation_proposal(info)]
    for proposal in activations:
        evolution.approve_skill_activation(connection, proposal.data['activation_id'], proposal.fact_sha256)
    evolution.activate_approved_skill(connection, activations[0].data['activation_id'], activations[0].fact_sha256)
    other = support.candidate(info, approve=True, materialize=False)
    info['alternate_keys'] = {
        'skill_evolution_candidates': other['revision'].data['revision_id'],
        'skill_promotion_receipts': second.data['proposal_id'],
        'skill_activation_events': activations[1].data['activation_id'],
    }
    try:
        yield info
    finally:
        connection.close()


@pytest.mark.parametrize('table', ('skill_evolution_candidates', 'skill_promotion_receipts', 'skill_activation_events'))
def test_alternate_unique_collision_cannot_replace_an_old_fact(replacement_context, table):
    connection = replacement_context['connection']
    key = TABLE_KEYS[table]
    alternate = replacement_context['alternate_keys'][table]
    row = connection.execute('SELECT * FROM main.' + table).fetchone()
    assert row[key] != alternate
    assert connection.execute('SELECT 1 FROM main.' + table + ' WHERE ' + key + '=?', (alternate,)).fetchone() is None
    before = support.facts(connection)
    # The new PK has a real parent/approval. Its secondary UNIQUE identity is
    # already consumed by a different PK, so plain REPLACE must never delete it.
    replacement = _changed(row, **{key: alternate})
    with pytest.raises(sqlite3.IntegrityError):
        _raw_insert(connection, table, replacement, replace=True)
    assert support.facts(connection) == before
    assert not connection.in_transaction


OPERATIONS = {
    'governance': 'evolution_governance',
    'case': 'evolution_cases',
    'revision_intent': 'skill_revision_intents',
    'revision_proposal': 'skill_revision_proposals',
    'revision_approval': 'skill_revision_approvals',
    'candidate_card': 'skill_versions',
    'candidate_event': 'skill_state_events',
    'candidate_receipt': 'skill_evolution_candidates',
    'promotion_proposal': 'skill_promotion_proposals',
    'promotion_approval': 'skill_promotion_approvals',
    'promotion_event': 'skill_state_events',
    'promotion_receipt': 'skill_promotion_receipts',
    'activation_proposal': 'skill_activation_proposals',
    'activation_approval': 'skill_activation_approvals',
    'activation_event': 'skill_activation_events',
}


def prepare_operation(path, stage):
    """Commit prerequisites; the returned callable owns exactly one write TX."""
    info = support.setup(path, governed=stage != 'governance')
    connection = info['connection']
    if stage == 'governance':
        return info, lambda: evolution.enable_evolution_governance(connection, info['policy'])
    create_case = lambda: evolution.create_evolution_case(
        connection, info['reference'].ref,
        {'assessment_id': info['source_assessment'].data['assessment_id']},
        'Explicit deterministic storage verification')
    if stage == 'case':
        return info, create_case
    case = create_case()
    info['case'] = case
    reserve = lambda: evolution.reserve_revision_intent(connection, case.data['case_id'], support.draft_for(info))
    if stage == 'revision_intent':
        return info, reserve
    intent = reserve()
    revision_id = intent.data['revision_id']
    record = lambda: evolution.record_revision_proposal(connection, revision_id)
    if stage == 'revision_proposal':
        return info, record
    revision = record()
    info['revision'] = revision
    approve_revision = lambda: evolution.approve_skill_revision(connection, revision_id, revision.fact_sha256)
    if stage == 'revision_approval':
        return info, approve_revision
    info['approval'] = approve_revision()
    materialize = lambda: evolution.materialize_skill_candidate(connection, revision_id)
    if stage.startswith('candidate_'):
        return info, materialize
    card = materialize()
    info['card'] = card
    info['manager'].promote(card.skill_id, card.skill_version, 'SHADOW')
    info.update(support.evaluate(info, card))
    propose = lambda: evolution.propose_skill_promotion(
        connection, case.data['case_id'], card.ref, info['assessment'].data['assessment_id'],
        gate_policy_id=support.POLICY_ID)
    if stage == 'promotion_proposal':
        return info, propose
    proposal = propose()
    info['promotion'] = proposal
    proposal_id = proposal.data['proposal_id']
    approve_promotion = lambda: evolution.approve_skill_promotion(connection, proposal_id, proposal.fact_sha256)
    if stage == 'promotion_approval':
        return info, approve_promotion
    approve_promotion()
    promote = lambda: evolution.promote_evaluated_skill(connection, proposal_id, proposal.fact_sha256)
    if stage.startswith('promotion_'):
        return info, promote
    promote()
    propose_activation = lambda: activation_proposal(info)
    if stage == 'activation_proposal':
        return info, propose_activation
    activation = propose_activation()
    info['activation'] = activation
    activation_id = activation.data['activation_id']
    approve_activation = lambda: evolution.approve_skill_activation(connection, activation_id, activation.fact_sha256)
    if stage == 'activation_approval':
        return info, approve_activation
    approve_activation()
    return info, lambda: evolution.activate_approved_skill(connection, activation_id, activation.fact_sha256)


@pytest.mark.parametrize('stage', tuple(OPERATIONS))
@pytest.mark.parametrize('failure', ('ABORT', 'IGNORE'))
def test_real_insert_failure_rolls_back_the_whole_owned_operation(tmp_path, stage, failure):
    info, operation = prepare_operation(tmp_path / 'insert_fault', stage)
    connection = info['connection']
    try:
        before = support.facts(connection)
        message = ", 'injected evolution write failure'" if failure == 'ABORT' else ''
        connection.execute('CREATE TEMP TRIGGER evolution_insert_fault BEFORE INSERT ON main.'
                           + OPERATIONS[stage] + ' BEGIN SELECT RAISE(' + failure + message + '); END')
        with pytest.raises(ERRORS):
            operation()
        assert support.facts(connection) == before
        assert not connection.in_transaction
        connection.execute('DROP TRIGGER evolution_insert_fault')
        # A failed transaction did not consume an identity or reserve a version.
        operation()
        assert not connection.in_transaction
        if stage.startswith('candidate_'):
            versions = connection.execute('SELECT skill_version FROM skill_versions ORDER BY skill_version').fetchall()
            assert [r[0] for r in versions] == [1, 2]
        if stage.startswith('promotion_') and stage not in ('promotion_proposal', 'promotion_approval'):
            assert connection.execute('SELECT COUNT(*) FROM skill_promotion_receipts').fetchone()[0] == 1
            assert info['manager'].get_current_state(info['card'].skill_id, info['card'].skill_version) == 'TRUSTED'
    finally:
        connection.close()


@pytest.mark.parametrize('stage', tuple(OPERATIONS))
def test_real_commit_denial_preserves_every_old_and_new_fact(tmp_path, stage):
    info, operation = prepare_operation(tmp_path / 'commit_fault', stage)
    connection = info['connection']
    try:
        before = support.facts(connection)
        inserted, denied = False, False
        def deny_commit(action, name, value, database, source):
            nonlocal inserted, denied
            if action == sqlite3.SQLITE_INSERT and name == OPERATIONS[stage]:
                inserted = True
            if inserted and action == sqlite3.SQLITE_TRANSACTION and name == 'COMMIT':
                denied = True
                return sqlite3.SQLITE_DENY
            return sqlite3.SQLITE_OK
        connection.set_authorizer(deny_commit)
        try:
            with pytest.raises(sqlite3.Error):
                operation()
        finally:
            connection.set_authorizer(None)
        assert inserted and denied, 'The test must deny the actual SQLite COMMIT after the selected insertion'
        assert support.facts(connection) == before
        assert not connection.in_transaction
        # Check durability from a separate observer, not only the writing connection.
        observer = reopen(info['path'])
        try:
            assert support.facts(observer) == before
        finally:
            observer.close()
        operation()
        assert not connection.in_transaction
    finally:
        connection.close()


@pytest.mark.parametrize('stage', tuple(OPERATIONS))
def test_every_write_preserves_an_active_caller_transaction(tmp_path, stage):
    info, operation = prepare_operation(tmp_path / 'caller_transaction', stage)
    connection = info['connection']
    try:
        connection.execute('CREATE TABLE caller_marker(value INTEGER)')
        before = support.facts(connection)
        connection.execute('BEGIN IMMEDIATE')
        connection.execute('INSERT INTO caller_marker VALUES(71)')
        with pytest.raises(ValueError):
            operation()
        assert connection.in_transaction
        assert connection.execute('SELECT value FROM caller_marker').fetchone()[0] == 71
        after = support.facts(connection)
        after['caller_marker'] = []
        assert after == before
        connection.rollback()
        assert support.facts(connection) == before
    finally:
        connection.rollback()
        connection.close()


def test_initializer_preserves_active_caller_transaction_and_its_uncommitted_ddl(tmp_path):
    connection = previous(tmp_path / 'caller_initialize.sqlite3')
    try:
        before = objects(connection)
        connection.execute('BEGIN IMMEDIATE')
        connection.execute('CREATE TABLE caller_marker(value INTEGER)')
        connection.execute('INSERT INTO caller_marker VALUES(83)')
        with pytest.raises(ValueError, match='caller transaction'):
            evolution.initialize_skill_evolution_schema(connection)
        assert connection.in_transaction
        assert connection.execute('SELECT value FROM caller_marker').fetchone()[0] == 83
        assert [row for row in objects(connection) if row[2] != 'caller_marker'] == before
        connection.rollback()
        assert objects(connection) == before
    finally:
        connection.close()


def test_convenience_revision_failure_preserves_only_the_committed_intent(tmp_path):
    info = support.setup(tmp_path / 'durable_intent')
    connection = info['connection']
    try:
        case = evolution.create_evolution_case(connection, info['reference'].ref,
            {'assessment_id': info['source_assessment'].data['assessment_id']}, 'Check two-phase drafting')
        before = support.facts(connection)
        connection.execute("CREATE TEMP TRIGGER reject_revision BEFORE INSERT ON main.skill_revision_proposals "
                           "BEGIN SELECT RAISE(ABORT,'reject revision response'); END")
        with pytest.raises(ERRORS):
            evolution.create_revision_proposal(connection, case.data['case_id'], support.draft_for(info))
        after = support.facts(connection)
        assert len(after['skill_revision_intents']) == len(before['skill_revision_intents']) + 1
        assert after['skill_revision_proposals'] == before['skill_revision_proposals']
        intent_rows = after.pop('skill_revision_intents')
        expected = dict(before)
        expected.pop('skill_revision_intents')
        assert after == expected
        assert json.loads(intent_rows[-1]['fact_json'])['case_id'] == case.data['case_id']
        assert not connection.in_transaction
    finally:
        connection.close()


def test_concurrent_candidate_consumption_creates_one_contiguous_version(tmp_path):
    info, _ = prepare_operation(tmp_path / 'candidate_race', 'candidate_receipt')
    connection, revision_id = info['connection'], info['revision'].data['revision_id']
    before = support.facts(connection)
    barrier = Barrier(2)
    def attempt(_):
        writer = reopen(info['path'])
        try:
            barrier.wait(timeout=10)
            try:
                card = evolution.materialize_skill_candidate(writer, revision_id)
                return ('created', card.skill_version)
            except ERRORS as error:
                return ('rejected', type(error).__name__)
        finally:
            assert not writer.in_transaction
            writer.close()
    try:
        with ThreadPoolExecutor(max_workers=2) as pool:
            results = list(pool.map(attempt, range(2)))
        assert sorted(r[0] for r in results) == ['created', 'rejected']
        after = support.facts(connection)
        assert [r['skill_version'] for r in after['skill_versions']] == [1, 2]
        assert len(after['skill_evolution_candidates']) == 1
        assert len(after['skill_state_events']) == len(before['skill_state_events']) + 1
        assert info['manager'].get_current_state(info['reference'].skill_id, 2) == 'CANDIDATE'
        assert after['skill_versions'][0] == before['skill_versions'][0]
        with pytest.raises(ERRORS):
            evolution.materialize_skill_candidate(connection, revision_id)
        assert support.facts(connection) == after
    finally:
        connection.close()


def test_concurrent_promotion_commits_one_event_and_one_receipt(tmp_path):
    info, _ = prepare_operation(tmp_path / 'promotion_race', 'promotion_receipt')
    connection, proposal = info['connection'], info['promotion']
    before = support.facts(connection)
    barrier = Barrier(2)
    def attempt(_):
        writer = reopen(info['path'])
        try:
            barrier.wait(timeout=10)
            try:
                event = evolution.promote_evaluated_skill(writer, proposal.data['proposal_id'], proposal.fact_sha256)
                return ('promoted', event.state)
            except ERRORS as error:
                return ('rejected', type(error).__name__)
        finally:
            assert not writer.in_transaction
            writer.close()
    try:
        with ThreadPoolExecutor(max_workers=2) as pool:
            results = list(pool.map(attempt, range(2)))
        assert sorted(r[0] for r in results) == ['promoted', 'rejected']
        after = support.facts(connection)
        assert len(after['skill_promotion_approvals']) == len(before['skill_promotion_approvals']) == 1
        assert len(after['skill_promotion_receipts']) == 1
        assert len(after['skill_state_events']) == len(before['skill_state_events']) + 1
        assert info['manager'].get_current_state(info['card'].skill_id, info['card'].skill_version) == 'TRUSTED'
        assert after['skill_versions'] == before['skill_versions']
        with pytest.raises(ERRORS):
            evolution.promote_evaluated_skill(connection, proposal.data['proposal_id'], proposal.fact_sha256)
        assert support.facts(connection) == after
    finally:
        connection.close()


def test_waiting_legacy_promotion_rechecks_governance_after_acquiring_write_lock(tmp_path):
    info = support.setup(tmp_path / 'enable_race', governed=False)
    connection = info['connection']
    card = info['manager'].create_version(info['reference'].skill_id, name='Pending legacy candidate',
        description='', instructions='Preserve exact bytes.', allowed_tools=list(info['reference'].allowed_tools),
        source=SkillSource('DERIVED', info['reference'].ref))
    info['manager'].promote(card.skill_id, card.skill_version, 'SHADOW')
    enable_has_lock, old_promotion_attempted = Event(), Event()
    def enable():
        writer = reopen(info['path'])
        def observe(sql):
            if sql.lstrip().upper().startswith('INSERT INTO MAIN.EVOLUTION_GOVERNANCE '):
                assert writer.in_transaction
                enable_has_lock.set()
                assert old_promotion_attempted.wait(10)
        writer.set_trace_callback(observe)
        try:
            evolution.enable_evolution_governance(writer, info['policy'])
            return 'enabled'
        finally:
            writer.close()
    def promote_old():
        assert enable_has_lock.wait(10)
        writer = reopen(info['path'])
        writer.set_trace_callback(lambda sql: old_promotion_attempted.set() if sql == 'BEGIN IMMEDIATE' else None)
        try:
            with pytest.raises(ERRORS):
                SkillManager(writer).promote(card.skill_id, card.skill_version, 'TRUSTED')
            assert not writer.in_transaction
            return 'rejected'
        finally:
            writer.close()
    try:
        with ThreadPoolExecutor(max_workers=2) as pool:
            enabled = pool.submit(enable)
            rejected = pool.submit(promote_old)
            assert enabled.result(timeout=20) == 'enabled'
            assert rejected.result(timeout=20) == 'rejected'
        assert enable_has_lock.is_set() and old_promotion_attempted.is_set()
        assert info['manager'].get_current_state(card.skill_id, card.skill_version) == 'SHADOW'
        assert connection.execute('SELECT COUNT(*) FROM evolution_governance').fetchone()[0] == 1
        assert connection.execute('SELECT COUNT(*) FROM skill_promotion_receipts').fetchone()[0] == 0
    finally:
        connection.close()
