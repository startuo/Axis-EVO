"""Read only ordinary tables from a checked SQLite file snapshot."""

from contextlib import closing
from pathlib import Path
import sqlite3
from tempfile import TemporaryDirectory

from .agent_preview_text import public_excerpt
from .agent_workspace import fail

_MAX_TABLES = 256
_ESTIMATE_CAP = 2_000


def _identifier(value):
    return '"' + value.replace('"','""') + '"'


def sqlite_preview(raw, budget, *, sheet, start, count):
    if not raw.startswith(b'SQLite format 3\0'):
        fail('DOCUMENT_INVALID', '此文件不含 SQLite 数据库文件头。', 422)
    with TemporaryDirectory(prefix='axis-preview-') as directory:
        # Match the digest of the fenced bytes and never open the source WAL.
        snapshot = Path(directory) / 'snapshot.sqlite'
        snapshot.write_bytes(raw)
        with closing(sqlite3.connect(snapshot.as_uri()+'?mode=ro&immutable=1', uri=True)) as connection:
            connection.execute('PRAGMA query_only=ON')
            connection.execute('PRAGMA trusted_schema=OFF')
            ticks = 0

            def limit_operations():
                nonlocal ticks
                ticks += 1
                return ticks > 2_000

            connection.set_progress_handler(limit_operations, 1_000)
            return _tables(connection, budget, sheet, start, count)


def _tables(connection, budget, sheet, start, count):
    tables = connection.execute("""
        SELECT s.name, s.sql FROM sqlite_schema s
        JOIN pragma_table_list t ON t.schema='main' AND s.name=t.name
        WHERE t.type='table' AND s.type='table' AND substr(s.name,1,7)!='sqlite_'
        ORDER BY s.name LIMIT ?
    """, (_MAX_TABLES+1,)).fetchall()
    if len(tables)>_MAX_TABLES:
        fail('DOCUMENT_EXPANSION_LIMIT', '数据库表清单超过预览上限。', 413)
    metadata, counts = [], {}
    # Reserve the text budget for row data when a table is explicitly selected.
    for name, ddl in tables:
        approximate = connection.execute(
            f'SELECT count(*) FROM (SELECT 1 FROM {_identifier(name)} LIMIT ?)', (_ESTIMATE_CAP,)
        ).fetchone()[0]
        counts[name] = approximate
        metadata.append({'name':name,'rowEstimate':approximate,'lowerBound':approximate==_ESTIMATE_CAP,
                         'ddl':budget.take(public_excerpt((ddl or '')[:420])) if sheet is None else ''})
    result = {'kind':'database','tables':metadata,'sheet':sheet,'startRow':start,
              'header':[],'rows':[],'nextRow':None}
    if sheet is None:
        return result
    if sheet not in counts:
        fail('DOCUMENT_RANGE_INVALID', '请选择清单中的普通数据表。', 404)
    if counts[sheet]<_ESTIMATE_CAP and start>max(1,counts[sheet]):
        fail('DOCUMENT_RANGE_INVALID', '请选择数据表实际范围内的行。')
    cols = [row[0] for row in connection.execute(
        'SELECT name FROM pragma_table_xinfo(?, ?) WHERE hidden=0 ORDER BY cid LIMIT ?', (sheet,'main',96))]
    columns = ', '.join(
        f"CASE WHEN typeof({ident})='blob' THEN '[BLOB]' ELSE substr({ident},1,2000) END"
        for ident in map(_identifier, cols))
    rows = connection.execute(f'SELECT {columns} FROM {_identifier(sheet)} LIMIT ? OFFSET ?',
                              (count+1,start-1)).fetchall()
    result.update(header=cols, rows=[budget.row(row) for row in rows[:count]],
                  nextRow=start+count if len(rows)>count else None)
    return result
