"""Versioned, independent SQLite storage."""
from contextlib import closing, contextmanager
from datetime import datetime, timezone
from pathlib import Path
import sqlite3
from uuid import uuid4

from ..schemas import no_redirected_parents
from .redaction import MemoryFault


TARGET_SCHEMA_VERSION = 2
_V1 = (
    """CREATE TABLE memory_items (
       id TEXT PRIMARY KEY,
       scope TEXT NOT NULL CHECK(scope IN ('workspace','global')),
       workspace_id TEXT NOT NULL DEFAULT '',
       category TEXT NOT NULL CHECK(category IN ('constraint','pitfall','decision','preference','fact')),
       status TEXT NOT NULL CHECK(status IN ('confirmed','candidate','conflict_pending','superseded','tombstoned')),
       source TEXT NOT NULL CHECK(source IN ('user_command','user_ui','evidence_bound','model_inferred','vault_readonly','external_mcp')),
       title TEXT NOT NULL CHECK(length(title)<=120),
       summary TEXT NOT NULL CHECK(length(summary)<=320),
       content TEXT NOT NULL CHECK(length(content)<=4096),
       content_sha256 TEXT NOT NULL,
       conflict_key TEXT NOT NULL DEFAULT '',
       supersedes_id TEXT REFERENCES memory_items(id),
       evidence_refs_json TEXT NOT NULL DEFAULT '[]',
       allow_l0_injection INTEGER NOT NULL DEFAULT 1 CHECK(allow_l0_injection IN (0,1)),
       allow_tool_retrieval INTEGER NOT NULL DEFAULT 1 CHECK(allow_tool_retrieval IN (0,1)),
       allow_vault_export INTEGER NOT NULL DEFAULT 0 CHECK(allow_vault_export IN (0,1)),
       token_count INTEGER NOT NULL,
       hit_count INTEGER NOT NULL DEFAULT 0,
       last_hit_at TEXT,
       created_at TEXT NOT NULL,
       updated_at TEXT NOT NULL,
       CHECK((scope='global' AND workspace_id='') OR (scope='workspace' AND workspace_id<>'')))""",
    """CREATE VIRTUAL TABLE memory_fts USING fts5(memory_id UNINDEXED, title, summary, content, search_terms)""",
    """CREATE TABLE memory_tombstones (
       id TEXT PRIMARY KEY,
       memory_id TEXT NOT NULL UNIQUE REFERENCES memory_items(id),
       scope TEXT NOT NULL, workspace_id TEXT NOT NULL, conflict_key TEXT NOT NULL DEFAULT '',
       content_sha256 TEXT NOT NULL, reason TEXT NOT NULL, created_at TEXT NOT NULL)""",
    """CREATE TABLE memory_l0_snapshots (
       id TEXT PRIMARY KEY, workspace_id TEXT NOT NULL, conversation_id TEXT NOT NULL,
       epoch INTEGER NOT NULL CHECK(epoch>=1), item_ids_json TEXT NOT NULL,
       rendered_text TEXT NOT NULL, snapshot_sha256 TEXT NOT NULL,
       token_count INTEGER NOT NULL, budget_tokens INTEGER NOT NULL,
       invalidated_at TEXT, invalidated_reason TEXT, created_at TEXT NOT NULL,
       UNIQUE(conversation_id,epoch))""",
    """CREATE TABLE memory_audit_events (
       seq INTEGER PRIMARY KEY AUTOINCREMENT, event_type TEXT NOT NULL,
       workspace_id TEXT NOT NULL, memory_id TEXT NOT NULL DEFAULT '',
       payload_json TEXT NOT NULL, created_at TEXT NOT NULL)""",
    """CREATE TRIGGER memory_audit_no_update BEFORE UPDATE ON memory_audit_events
       BEGIN SELECT RAISE(ABORT,'immutable memory audit'); END""",
    """CREATE TRIGGER memory_audit_no_delete BEFORE DELETE ON memory_audit_events
       BEGIN SELECT RAISE(ABORT,'immutable memory audit'); END""",
    """CREATE TRIGGER memory_audit_no_replace BEFORE INSERT ON memory_audit_events
       WHEN EXISTS (SELECT 1 FROM memory_audit_events WHERE seq=NEW.seq)
       BEGIN SELECT RAISE(ABORT,'immutable memory audit'); END""",
    "CREATE INDEX memory_scope_state ON memory_items(scope,workspace_id,status,category,updated_at)",
    "CREATE INDEX memory_tombstone_scope ON memory_tombstones(scope,workspace_id,content_sha256,conflict_key)",
    """CREATE UNIQUE INDEX memory_confirmed_key ON memory_items(scope,workspace_id,conflict_key)
       WHERE status='confirmed' AND conflict_key<>''""",
)


def utc_now():
    return datetime.now(timezone.utc).isoformat(timespec='microseconds')


def checked_path(path):
    try:
        no_redirected_parents(path)
    except ValueError as error:
        raise MemoryFault('MEMORY_STORE_PATH', '记忆数据目录包含重定向路径。', 409) from error
    return path


def _backup(path, version):
    backups = checked_path(path.parent / 'backups')
    backups.mkdir(exist_ok=True)
    stamp = datetime.now(timezone.utc).strftime('%Y%m%dT%H%M%S%fZ')
    final = backups / f'memory-v{version}-{stamp}.sqlite3'
    partial = backups / f'.memory-{uuid4().hex}.partial'
    try:
        with closing(sqlite3.connect(path.as_uri() + '?mode=ro', uri=True)) as source:
            with closing(sqlite3.connect(partial)) as target:
                source.backup(target)
                target.commit()
        partial.replace(final)
    finally:
        partial.unlink(missing_ok=True)
    return backups


def _apply_v1(connection):
    for statement in _V1:
        connection.execute(statement)
    connection.execute('PRAGMA user_version=1')


def _apply_v2(connection):
    connection.execute("""CREATE TABLE memory_vault_sources (
        workspace_id TEXT NOT NULL, scope TEXT NOT NULL CHECK(scope IN ('workspace','global')),
        source_path TEXT NOT NULL, file_sha256 TEXT NOT NULL,
        memory_id TEXT NOT NULL REFERENCES memory_items(id), updated_at TEXT NOT NULL,
        PRIMARY KEY(workspace_id,scope,source_path))""")
    connection.execute('PRAGMA user_version=2')


def _connect(path):
    for name in (path.name, path.name+'-wal', path.name+'-shm', path.name+'-journal'):
        checked_path(path.with_name(name))
    connection = sqlite3.connect(path, isolation_level=None, timeout=5)
    try:
        connection.row_factory = sqlite3.Row
        connection.execute('PRAGMA busy_timeout=5000')
        connection.execute('PRAGMA foreign_keys=ON')
        connection.execute('PRAGMA synchronous=FULL')
        return connection
    except BaseException:
        connection.close()
        raise


def initialize(path):
    path = checked_path(Path(path).absolute())
    path.parent.mkdir(parents=True, exist_ok=True)
    existed = path.exists()
    with closing(_connect(path)) as connection:
        version = connection.execute('PRAGMA user_version').fetchone()[0]
        if version > TARGET_SCHEMA_VERSION:
            raise MemoryFault('MEMORY_SCHEMA_NEWER_THAN_RUNTIME', '记忆库版本高于当前运行时。', 409)
        mode = connection.execute('PRAGMA journal_mode=WAL').fetchone()[0]
        if mode != 'wal':
            raise MemoryFault('MEMORY_STORE_UNAVAILABLE', '无法启用记忆库事务日志。', 503)
        if version == TARGET_SCHEMA_VERSION:
            return
        # Reserve the write lock while a separate read connection backs up the old database.
        connection.execute('BEGIN IMMEDIATE')
        backups = None
        try:
            version = connection.execute('PRAGMA user_version').fetchone()[0]
            if version > TARGET_SCHEMA_VERSION:
                raise MemoryFault('MEMORY_SCHEMA_NEWER_THAN_RUNTIME', '记忆库版本高于当前运行时。', 409)
            if version < TARGET_SCHEMA_VERSION and (existed or version > 0):
                backups = _backup(path, version)
            if version < 1:
                _apply_v1(connection)
            if version < 2:
                _apply_v2(connection)
            connection.commit()
        except BaseException:
            connection.rollback()
            raise
    if backups:
        kept = sorted(backups.glob('memory-v*-*.sqlite3'), key=lambda file: file.name.split('-', 2)[-1])
        for file in kept[:-10]:
            checked_path(file).unlink()


@contextmanager
def transaction(path, *, write=False):
    with closing(_connect(path)) as connection:
        version = connection.execute('PRAGMA user_version').fetchone()[0]
        if version != TARGET_SCHEMA_VERSION:
            code = 'MEMORY_SCHEMA_NEWER_THAN_RUNTIME' if version > TARGET_SCHEMA_VERSION else 'MEMORY_STORE_UNAVAILABLE'
            raise MemoryFault(code, '记忆库版本与当前运行时不兼容。', 409)
        connection.execute('BEGIN IMMEDIATE' if write else 'BEGIN')
        try:
            yield connection
            connection.commit()
        except BaseException:
            connection.rollback()
            raise
