"""Read-only witness queries against the existing Agent journal."""
from contextlib import closing
import hashlib
import json
import sqlite3

from .redaction import MemoryFault, scan_sensitive_text
from .schema import checked_path


_KINDS = ('turn', 'terminal', 'tool_result', 'agent_feedback', 'verification_result')


def _payload(row):
    raw = row['payload_json']
    if hashlib.sha256(raw.encode('utf-8')).hexdigest() != row['payload_sha256']:
        raise MemoryFault('MEMORY_EVIDENCE_INTEGRITY', '历史回执摘要不一致。', 409)
    return json.loads(raw)


def _record(connection, wid, identity):
    return connection.execute(
        'SELECT * FROM agent_records WHERE workspace_id=? AND id=?', (wid, identity)).fetchone()


def _witness(connection, wid, row):
    if row['kind'] not in _KINDS:
        return None
    turn = row if row['kind'] == 'turn' else _record(connection, wid, row['parent_id'])
    if turn is None or turn['kind'] != 'turn' or _payload(turn).get('evaluation'):
        return None
    payload = _payload(row)
    status = payload.get('evaluation') if row['kind'] == 'agent_feedback' else payload.get('status')
    if row['kind'] == 'verification_result':
        status = (payload.get('result') or {}).get('status')
    return {'kind':row['kind'], 'id':row['id'], 'turnId':turn['id'], 'status':status}


def _summary(kind, payload):
    if kind == 'turn':
        if payload.get('command') in ('remember', 'forget', 'memory'):
            return ''
        return payload.get('prompt', '')
    if kind == 'terminal':
        if str(payload.get('completionBasis', '')).startswith('HOST_MEMORY_'):
            return ''
        return ' '.join(str(payload.get(key) or '') for key in ('status', 'code', 'answer'))
    if kind == 'agent_feedback':
        return ' '.join(str(payload.get(key) or '') for key in ('evaluation', 'comment'))
    if kind == 'verification_result':
        result = payload.get('result') or {}
        return ' '.join(str(value or '') for value in (payload.get('name'), result.get('status'), result.get('exitCode')))
    if (payload.get('data') or {}).get('source') == 'LOCAL_MEMORY':
        return ''
    return ' '.join(str(payload.get(key) or '') for key in ('status', 'code', 'message'))


class L2Bridge:
    def __init__(self, path):
        self.path = path

    def _connection(self):
        for suffix in ('', '-wal', '-shm'):
            checked_path(self.path.with_name(self.path.name + suffix))
        connection = sqlite3.connect(self.path.as_uri() + '?mode=ro', uri=True)
        connection.row_factory = sqlite3.Row
        connection.execute('PRAGMA query_only=ON')
        return connection

    def verify_evidence_refs(self, workspace_id, refs):
        if type(refs) not in (list, tuple) or not 1 <= len(refs) <= 32 or not self.path.is_file():
            raise MemoryFault('MEMORY_EVIDENCE_REQUIRED', '需要同工作区可核对的历史回执。', 409)
        verified = []
        seen = set()
        with closing(self._connection()) as connection:
            workspace = _record(connection, workspace_id, workspace_id)
            # Workspace rows are roots and may have an empty workspace_id.
            if workspace is None:
                workspace = connection.execute(
                    "SELECT * FROM agent_records WHERE kind='workspace' AND id=?", (workspace_id,)).fetchone()
            if workspace is None or _payload(workspace).get('internalEvaluation'):
                raise MemoryFault('MEMORY_EVIDENCE_REQUIRED', '需要公开工作区的回执。', 409)
            for ref in refs:
                if (type(ref) is not dict or not {'kind', 'id'} <= ref.keys() <= {'kind','id','turnId','status'}
                        or type(ref['id']) is not str or len(ref['id']) > 128):
                    raise MemoryFault('MEMORY_EVIDENCE_INVALID', '历史回执引用无效。')
                row = _record(connection, workspace_id, ref['id'])
                observed = _witness(connection, workspace_id, row) if row else None
                if observed is None or any(observed[key] != value for key, value in ref.items()):
                    raise MemoryFault('MEMORY_EVIDENCE_INVALID', '历史回执不存在或不属于当前工作区。', 409)
                if observed['id'] not in seen:
                    verified.append(observed)
                    seen.add(observed['id'])
        return verified

    def session_search(self, workspace_id, query, *, limit=5, max_tokens=700, excluded_text=()):
        from .snapshot import token_count
        if not self.path.is_file():
            return []
        terms = query.casefold().split()
        result = []
        remaining = max_tokens
        with closing(self._connection()) as connection:
            root = connection.execute(
                "SELECT * FROM agent_records WHERE kind='workspace' AND id=?", (workspace_id,)).fetchone()
            if root is None or _payload(root).get('internalEvaluation'):
                return []
            rows = connection.execute(
                """SELECT * FROM agent_records WHERE workspace_id=?
                   AND kind IN ('turn','terminal','tool_result','agent_feedback','verification_result')
                   ORDER BY seq DESC LIMIT 512""", (workspace_id,))
            for row in rows:
                if not (fact := _witness(connection, workspace_id, row)):
                    continue
                text = _summary(row['kind'], _payload(row))
                if (not text or not all(term in text.casefold() for term in terms)
                        or any(hidden in text for hidden in excluded_text)):
                    continue
                try:
                    scan_sensitive_text(text)
                except MemoryFault:
                    continue
                first = text.casefold().find(terms[0])
                excerpt = text[max(0, first-80):max(0, first-80)+320]
                size = token_count(excerpt)
                if size > remaining:
                    continue
                result.append({**fact, 'recordId':fact['id'], 'summary':excerpt, 'createdAt':row['created_at']})
                remaining -= size
                if len(result) == limit:
                    break
        return result
