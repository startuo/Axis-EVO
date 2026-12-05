"""Schema signatures derived from the same DDL used to initialize a store."""
from collections.abc import Callable
from contextlib import closing
from functools import cached_property
import sqlite3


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
