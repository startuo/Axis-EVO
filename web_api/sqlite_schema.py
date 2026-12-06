"""SQLite schema contracts and bounded read-only database access."""
from collections.abc import Callable
from contextlib import closing, contextmanager
from functools import cached_property
from pathlib import Path
import sqlite3

from .schemas import ApiError, MAX_DATABASE_BYTES, no_redirected_parents


def has_temporary_objects(connection: sqlite3.Connection, names: tuple[str, ...]) -> bool:
    """Use SQLite identifier matching when checking reserved names in TEMP."""
    placeholders = ', '.join('?' for _ in names)
    return connection.execute(
        f'SELECT 1 FROM temp.sqlite_master WHERE name COLLATE NOCASE IN ({placeholders})', names,
    ).fetchone() is not None


class SchemaContract:
    def __init__(self, tables: tuple[str, ...], ddl: str | Callable[[], str]):
        self._tables = tables
        self._ddl = ddl
        placeholders = ','.join('?' for _ in tables)
        self._query = (
            'SELECT type,name,tbl_name,sql FROM main.sqlite_master '
            f'WHERE tbl_name IN ({placeholders}) '
            "AND name NOT LIKE 'sqlite_%' ORDER BY type,name"
        )

    def objects(self, connection: sqlite3.Connection) -> tuple:
        return tuple(tuple(row) for row in connection.execute(self._query, self._tables))

    @cached_property
    def expected(self) -> tuple:
        ddl = self._ddl() if callable(self._ddl) else self._ddl
        with closing(sqlite3.connect(':memory:')) as reference:
            reference.executescript(ddl)
            return self.objects(reference)

    def matches(self, connection: sqlite3.Connection) -> bool:
        return self.objects(connection) == self.expected

    def has_temporary_objects(self, connection: sqlite3.Connection, *additional_names: str) -> bool:
        return has_temporary_objects(connection, self._tables + additional_names)


@contextmanager
def existing_database(path):
    path = Path(path).absolute()
    no_redirected_parents(path)
    if not path.is_file() or path.stat().st_size > MAX_DATABASE_BYTES:
        raise ApiError('STORAGE_UNPREPARED', 'An existing bounded database is required; run explicit setup.', 503)
    c = sqlite3.connect(path.as_uri()+'?mode=ro', uri=True, isolation_level=None, timeout=5)
    c.row_factory = sqlite3.Row
    try:
        c.execute('PRAGMA foreign_keys=ON')
        c.execute('PRAGMA trusted_schema=OFF')
        c.execute('PRAGMA query_only=ON')
        if c.execute('PRAGMA journal_mode').fetchone()[0] != 'wal':
            raise ValueError('Existing database must already use WAL')
        c.execute('BEGIN')
        yield c
    finally:
        c.rollback()
        c.close()
