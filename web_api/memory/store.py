"""Transactional admissions, retrieval and revocation for local memory."""
from contextlib import closing, contextmanager
import hashlib
import json
from pathlib import Path
import re
import sqlite3
from threading import Lock
import unicodedata
from uuid import uuid4

from .l2_bridge import L2Bridge
from .redaction import MemoryFault, scan_sensitive_text
from .schema import checked_path, initialize, transaction, utc_now
from .snapshot import (CATEGORIES, DEFAULT_BUDGET, NOT_TOMBSTONED, PRIORITY, VISIBLE,
                       compile_snapshot, latest, render_snapshot, snapshot_dto, token_count)


_STATES = ('confirmed','candidate','conflict_pending','superseded','tombstoned')
_SOURCES = ('user_command','user_ui','evidence_bound','model_inferred','vault_readonly','external_mcp')
_FLAGS = {'allowL0Injection':'allow_l0_injection','allowToolRetrieval':'allow_tool_retrieval',
          'allowVaultExport':'allow_vault_export'}
_CJK = re.compile(r'([\u3400-\u4dbf\u4e00-\u9fff\uf900-\ufaff\U00020000-\U000323af]+)')
_WORDS = re.compile(r'[^\W_]+')
_ID = re.compile(r'mem_[a-f0-9]{32}\Z')
_POOL = f"{VISIBLE} AND m.status='confirmed' AND m.allow_tool_retrieval=1 AND {NOT_TOMBSTONED}"
_GENERIC_TITLES = frozenset(('preference', 'preferences', 'constraint', 'constraints', 'decision', 'decisions',
    'memory', 'memories', 'meeting', 'general', 'generalnotes', 'projectnotes', 'important', 'importantnotice',
    '工作区默认偏好', '项目通用说明', '默认工作约定', '常用注意事项', '项目基本信息'))


def _normalized(text):
    return ' '.join(unicodedata.normalize('NFKC',text).casefold().split())


def _terms(text, *, query=False):
    for i, part in enumerate(_CJK.split(_normalized(text))):
        if i % 2:
            pairs = [part[j:j+2] for j in range(len(part)-1)]
            yield from (pairs or [part]) if query else [*part, *pairs]
        else:
            yield from _WORDS.findall(part)


def _text(value, cap, *, empty=False):
    if (type(value) is not str or len(value) > cap or not (value.strip() or empty)
            or any(ord(char) < 32 and char not in '\r\n\t' for char in value)):
        raise MemoryFault('MEMORY_INPUT_INVALID', '记忆字段无效或超出长度限制。')
    scan_sensitive_text(value)
    return value.strip()


def _filters(category, scope, limit, maximum):
    if (category is not None and category not in CATEGORIES or scope not in ('all','workspace','global')
            or type(limit) is not int or not 1 <= limit <= maximum):
        raise MemoryFault('MEMORY_QUERY_INVALID', '记忆检索参数无效。')


def _dto(row, *, full=True):
    refs = json.loads(row['evidence_refs_json'])
    result = {'id':row['id'],'scope':row['scope'],'category':row['category'],
              'title':row['title'],'summary':row['summary'],'updatedAt':row['updated_at'],
              'evidenceCount':len(refs)}
    if full:
        result.update(status=row['status'],workspaceId=row['workspace_id'],source=row['source'],
            content=row['content'],conflictKey=row['conflict_key'],supersedesId=row['supersedes_id'],
            tokenCount=row['token_count'],hitCount=row['hit_count'],lastHitAt=row['last_hit_at'],
            createdAt=row['created_at'])
        result.update({key:bool(row[column]) for key,column in _FLAGS.items()})
    return result


def _event(connection, event, wid, mid='', **payload):
    connection.execute("""INSERT INTO memory_audit_events(event_type,workspace_id,memory_id,payload_json,created_at)
        VALUES (?,?,?,?,?)""", (event,wid,mid,json.dumps(payload,ensure_ascii=False),utc_now()))


def _item(connection, wid, mid, *, scope='all'):
    if type(mid) is not str or not _ID.fullmatch(mid):
        raise MemoryFault('MEMORY_NOT_FOUND','记忆不存在或已遗忘。',404)
    row = connection.execute('SELECT * FROM memory_items WHERE id=?', (mid,)).fetchone()
    if row is None or row['status'] == 'tombstoned' or connection.execute(
            'SELECT 1 FROM memory_tombstones WHERE memory_id=?', (mid,)).fetchone():
        raise MemoryFault('MEMORY_NOT_FOUND','记忆不存在或已遗忘。',404)
    if (scope != 'all' and row['scope'] != scope) or (row['scope'] != 'global' and row['workspace_id'] != wid):
        raise MemoryFault('MEMORY_ACCESS_DENIED','当前工作区无法访问此记忆。',403)
    return row


def _index(connection, row):
    terms = ' '.join(_terms(' '.join(row[key] for key in ('title','summary','content'))))
    connection.execute('INSERT INTO memory_fts VALUES (?,?,?,?,?)',
        (row['id'],row['title'],row['summary'],row['content'],terms))


def _unindex(connection, mid):
    connection.execute('DELETE FROM memory_fts WHERE memory_id=?', (mid,))


def _invalidate(connection, mid, reason):
    return [row['id'] for row in connection.execute("""UPDATE memory_l0_snapshots
        SET invalidated_at=?,invalidated_reason=? WHERE invalidated_at IS NULL
        AND EXISTS(SELECT 1 FROM json_each(item_ids_json) WHERE value=?) RETURNING id""",
        (utc_now(),reason,mid))]


def _conflict(connection, scope, wid, key):
    if not key:
        return None
    return connection.execute("""SELECT id FROM memory_items WHERE scope=? AND workspace_id=?
        AND conflict_key=? AND status='confirmed'""", (scope,wid,key)).fetchone()


def _tombstone(connection, scope, wid, digest, key):
    return connection.execute("""SELECT memory_id FROM memory_tombstones WHERE scope=? AND workspace_id=?
        AND (content_sha256=? OR (?<>'' AND conflict_key=?)) LIMIT 1""",(scope,wid,digest,key,key)).fetchone()


def _supersede(connection, wid, old, new, now):
    connection.execute("UPDATE memory_items SET status='superseded',updated_at=? WHERE id=?", (now,old))
    _unindex(connection,old)
    _event(connection,'MEMORY_SUPERSEDED',wid,old,successorId=new)


def _search_rows(connection, wid, query, category, scope, limit, *, for_tool=True):
    terms = list(dict.fromkeys(_terms(query,query=True)))
    if not terms:
        return []
    expression = ' AND '.join(f'"{term}"' for term in terms)
    permission = " AND m.allow_tool_retrieval=1" if for_tool else ""
    return connection.execute(f"""SELECT m.* FROM memory_fts JOIN memory_items m ON m.id=memory_fts.memory_id
        WHERE {VISIBLE} AND m.status='confirmed' AND {NOT_TOMBSTONED}{permission}
        AND (?='all' OR m.scope=?) AND (? IS NULL OR m.category=?) AND memory_fts MATCH ?
        ORDER BY (bm25(memory_fts,0,2,1.5,1,1) + CASE WHEN m.scope='global' THEN 2 ELSE 0 END
            + ({PRIORITY})*0.25
            - julianday(m.updated_at)*0.00001), m.updated_at DESC,m.id
        LIMIT ?""", (wid,scope,scope,category,category,expression,limit)).fetchall()


class MemoryStore:
    def __init__(self, data_dir, *, db_path=None):
        self.path = Path(db_path).absolute() if db_path is not None else Path(data_dir).absolute() / 'memory.sqlite3'
        self.l2 = L2Bridge(self.path.with_name('agent.sqlite3'))
        self._ready = False
        self._lock = Lock()

    def prepare(self):
        with self._lock:
            if not self._ready:
                initialize(self.path)
                self._ready = True

    @contextmanager
    def _db(self, *, write=False):
        try:
            self.prepare()
            with transaction(self.path,write=write) as connection:
                yield connection
        except sqlite3.Error as error:
            raise MemoryFault('MEMORY_STORE_UNAVAILABLE','记忆库暂不可用。',503) from error

    def remember(self, workspace_id, content, *, scope='workspace', category='fact', title=None, summary=None,
                 source='user_command', conflict_key='', evidence_refs=(),
                 allow_l0_injection=True, allow_tool_retrieval=True, allow_vault_export=False, _vault_revision=None):
        if (type(workspace_id) is not str or not workspace_id or scope not in ('workspace','global')
                or category not in CATEGORIES or source not in _SOURCES
                or any(type(flag) is not bool for flag in (allow_l0_injection,allow_tool_retrieval,allow_vault_export))):
            raise MemoryFault('MEMORY_INPUT_INVALID','记忆来源或作用域无效。')
        body = _text(content,4096)
        title = _text(title if title is not None else ' '.join(body.split())[:120],120)
        summary = _text(summary if summary is not None else ' '.join(body.split())[:320],320)
        conflict_key = _normalized(_text(conflict_key,120,empty=True))
        refs = self.l2.verify_evidence_refs(workspace_id,evidence_refs) if evidence_refs or source == 'evidence_bound' else []
        digest = hashlib.sha256(_normalized(body).encode('utf-8')).hexdigest()
        wid = workspace_id if scope == 'workspace' else ''
        mid = 'mem_' + uuid4().hex
        confirmed = source in ('user_command','user_ui','evidence_bound')
        with self._db(write=True) as connection:
            if _vault_revision:
                path, file_sha = _vault_revision
                revision = connection.execute("""SELECT memory_id,file_sha256 FROM memory_vault_sources
                    WHERE workspace_id=? AND scope=? AND source_path=?""", (wid,scope,path)).fetchone()
                if revision and revision['file_sha256'] == file_sha:
                    return None
            tomb = _tombstone(connection,scope,wid,digest,conflict_key)
            if tomb and source not in ('user_command','user_ui'):
                _event(connection,'MEMORY_TOMBSTONE_BLOCKED',workspace_id,tomb['memory_id'],source=source)
            else:
                existing = connection.execute("""SELECT * FROM memory_items
                    WHERE scope=? AND workspace_id=? AND status IN (?,?) AND content_sha256=? AND conflict_key=?
                    AND (? NOT IN ('vault_readonly','external_mcp') OR source=?)
                    ORDER BY created_at DESC LIMIT 1""",
                    (scope,wid,'confirmed' if confirmed else 'candidate','confirmed' if confirmed else 'conflict_pending',
                     digest,conflict_key,source,source)).fetchone()
                if existing and not _vault_revision and json.loads(existing['evidence_refs_json']) == refs:
                    return _dto(existing)
                now = utc_now()
                old = _conflict(connection,scope,wid,conflict_key)
                status = 'confirmed' if confirmed else 'conflict_pending' if old else 'candidate'
                supersedes = old['id'] if old and confirmed else None
                if supersedes:
                    _supersede(connection,workspace_id,supersedes,mid,now)
                connection.execute("""INSERT INTO memory_items
                    (id,scope,workspace_id,category,status,source,title,summary,content,content_sha256,conflict_key,
                     supersedes_id,evidence_refs_json,allow_l0_injection,allow_tool_retrieval,allow_vault_export,
                     token_count,created_at,updated_at) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)""",
                    (mid,scope,wid,category,status,source,title,summary,body,digest,conflict_key,supersedes,
                     json.dumps(refs),allow_l0_injection,allow_tool_retrieval,allow_vault_export,token_count(body),now,now))
                current = _item(connection,workspace_id,mid)
                if confirmed:
                    _index(connection,current)
                if _vault_revision:
                    if revision:
                        connection.execute("""UPDATE memory_items SET status='superseded',updated_at=?
                            WHERE id=? AND status IN ('candidate','conflict_pending')""", (now,revision['memory_id']))
                    connection.execute("""INSERT INTO memory_vault_sources
                        (workspace_id,scope,source_path,file_sha256,memory_id,updated_at) VALUES (?,?,?,?,?,?)
                        ON CONFLICT(workspace_id,scope,source_path) DO UPDATE SET
                        file_sha256=excluded.file_sha256,memory_id=excluded.memory_id,updated_at=excluded.updated_at""",
                        (wid,scope,path,file_sha,mid,now))
                _event(connection,'MEMORY_EXPLICIT_REASSERTED' if tomb else 'MEMORY_CREATED',
                    workspace_id,mid,scope=scope,status=status,source=source)
                return _dto(current)
        raise MemoryFault('MEMORY_TOMBSTONE_BLOCKED','已遗忘事实不能由推断或历史回执重新加入。',409)

    def propose(self, workspace_id, content, **fields):
        return self.remember(workspace_id,content,source='model_inferred',**fields)

    def confirm(self, workspace_id, mid):
        with self._db(write=True) as connection:
            row = _item(connection,workspace_id,mid)
            if row['status'] not in ('candidate','conflict_pending'):
                raise MemoryFault('MEMORY_REVIEW_STATE','只能确认待审条目。',409)
            for key in ('title','summary','content','conflict_key'):
                scan_sensitive_text(row[key])
            if _tombstone(connection,row['scope'],row['workspace_id'],row['content_sha256'],row['conflict_key']):
                _event(connection,'MEMORY_TOMBSTONE_BLOCKED',workspace_id,mid,source='candidate_review')
            else:
                return self._confirm(connection,workspace_id,row)
        raise MemoryFault('MEMORY_TOMBSTONE_BLOCKED','已遗忘事实需要由用户显式重新记忆。',409)

    def _confirm(self, connection, workspace_id, row):
        mid = row['id']
        old = _conflict(connection,row['scope'],row['workspace_id'],row['conflict_key'])
        now = utc_now()
        supersedes = old['id'] if old else None
        if old:
            _supersede(connection,workspace_id,supersedes,mid,now)
        connection.execute("UPDATE memory_items SET status='confirmed',supersedes_id=?,updated_at=? WHERE id=?",
            (supersedes,now,mid))
        current = _item(connection,workspace_id,mid)
        _index(connection,current)
        _event(connection,'MEMORY_CONFIRMED',workspace_id,mid)
        return _dto(current)

    def forget(self, workspace_id, mid, reason='USER_FORGOT', *, reject=False, scope='all'):
        reason = _text(reason,120)
        with self._db(write=True) as connection:
            row = _item(connection,workspace_id,mid,scope=scope)
            if reject and row['status'] not in ('candidate','conflict_pending'):
                raise MemoryFault('MEMORY_REVIEW_STATE','只能拒绝待审条目。',409)
            now = utc_now()
            connection.execute("UPDATE memory_items SET status='tombstoned',updated_at=? WHERE id=?", (now,mid))
            _unindex(connection,mid)
            connection.execute("""INSERT INTO memory_tombstones
                (id,memory_id,scope,workspace_id,conflict_key,content_sha256,reason,created_at)
                VALUES (?,?,?,?,?,?,?,?)""", ('tomb_'+uuid4().hex,mid,row['scope'],row['workspace_id'],
                row['conflict_key'],row['content_sha256'],reason,now))
            invalidated = _invalidate(connection,mid,'TOMBSTONE')
            _event(connection,'MEMORY_REJECTED' if reject else 'MEMORY_TOMBSTONED',
                workspace_id,mid,invalidatedCount=len(invalidated))
            return {'memoryId':mid,'status':'tombstoned','invalidatedSnapshotIds':invalidated}

    def reject(self, workspace_id, mid):
        return self.forget(workspace_id,mid,'REJECTED_CANDIDATE',reject=True)

    def policy(self, workspace_id, mid, changes):
        if (type(changes) is not dict or not changes or not changes.keys() <= _FLAGS.keys()
                or any(type(value) is not bool for value in changes.values())):
            raise MemoryFault('MEMORY_INPUT_INVALID','用途开关无效。')
        with self._db(write=True) as connection:
            row = _item(connection,workspace_id,mid)
            columns = [_FLAGS[key] for key in changes]
            assignment = ','.join(f'{column}=?' for column in columns)
            connection.execute(f'UPDATE memory_items SET {assignment},updated_at=? WHERE id=?',
                (*changes.values(),utc_now(),mid))
            invalidated = (_invalidate(connection,mid,'PERMISSION_REVOKED')
                if row['allow_l0_injection'] and changes.get('allowL0Injection') is False else [])
            _event(connection,'MEMORY_POLICY_CHANGED',workspace_id,mid,flags=changes,invalidatedCount=len(invalidated))
            return {**_dto(_item(connection,workspace_id,mid)),'invalidatedSnapshotIds':invalidated}

    def search(self, workspace_id, query, *, category=None, scope='all', limit=6, max_tokens=600):
        query = _text(query,256)
        _filters(category,scope,limit,6)
        if type(max_tokens) is not int or not 1 <= max_tokens <= 600:
            raise MemoryFault('MEMORY_BUDGET_INVALID','检索预算无效。')
        result = []
        with self._db(write=True) as connection:
            for row in _search_rows(connection,workspace_id,query,category,scope,limit):
                cost = token_count(row['summary'])
                if cost > max_tokens:
                    continue
                result.append(_dto(row,full=False))
                max_tokens -= cost
            now = utc_now()
            connection.executemany("UPDATE memory_items SET hit_count=hit_count+1,last_hit_at=? WHERE id=?",
                ((now,row['id']) for row in result))
        return result

    def matching_ids(self, workspace_id, query):
        query = _text(query,256)
        with self._db() as connection:
            return [row['id'] for row in _search_rows(connection,workspace_id,query,None,'all',6,for_tool=False)]

    def read(self, workspace_id, mid, *, scope='all'):
        with self._db(write=True) as connection:
            item = _item(connection,workspace_id,mid,scope=scope)
            row = connection.execute(f"SELECT * FROM memory_items m WHERE id=? AND {_POOL}",
                (item['id'],workspace_id)).fetchone()
            if row is None:
                raise MemoryFault('MEMORY_ACCESS_DENIED','此记忆未授权检索。',403)
            connection.execute("UPDATE memory_items SET hit_count=hit_count+1,last_hit_at=? WHERE id=?",
                (utc_now(),mid))
            return _dto(row,full=False) | {'content':row['content']}

    def session_search(self, workspace_id, query, *, limit=5, max_tokens=700):
        query = _text(query,256)
        _filters(None,'workspace',limit,5)
        if type(max_tokens) is not int or not 1 <= max_tokens <= 700:
            raise MemoryFault('MEMORY_BUDGET_INVALID','历史检索预算无效。')
        _,_,_,hidden = self.replay_visibility(workspace_id,True)
        return self.l2.session_search(workspace_id,query,limit=limit,max_tokens=max_tokens,excluded_text=hidden)

    def find_repeated_pitfall_signals(self, workspace_id, *, min_evidence=2):
        with self._db() as connection:
            rows = connection.execute(f"""SELECT m.* FROM memory_items m WHERE m.workspace_id=?
                AND m.scope='workspace' AND m.category='pitfall' AND m.status='confirmed'
                AND {NOT_TOMBSTONED} AND m.evidence_refs_json<>'[]' ORDER BY m.updated_at DESC,m.id""",
                (workspace_id,)).fetchall()
        return self._repeated_pitfalls(workspace_id, rows, min_evidence)

    def _repeated_pitfalls(self, workspace_id, rows, min_evidence):
        result = []
        for row in rows:
            refs = self.l2.verify_evidence_refs(workspace_id,json.loads(row['evidence_refs_json']))
            failures = [ref for ref in refs if
                (ref['kind'] == 'tool_result' and ref['status'] and ref['status'] != 'SUCCESS')
                or (ref['kind'] == 'agent_feedback' and ref['status'] == 'NEEDS_IMPROVEMENT')]
            if len({ref['turnId'] for ref in failures}) >= max(2,min_evidence):
                result.append({'memoryId':row['id'],'title':row['title'],'evidenceRefs':failures,
                               'role':'READ_ONLY_CANDIDATE_SIGNAL'})
        return result

    def constellation(self, workspace_id, conversation_id=None):
        """Read one consistent projection without creating or migrating the memory database."""
        for suffix in ('', '-wal', '-shm', '-journal'):
            checked_path(self.path.with_name(self.path.name + suffix))
        if not self.path.is_file():
            return [], set(), [], [], 0
        try:
            with closing(sqlite3.connect(self.path.as_uri() + '?mode=ro', uri=True)) as db:
                db.row_factory = sqlite3.Row
                db.execute('BEGIN')
                rows = db.execute(f"""SELECT m.* FROM memory_items m WHERE m.workspace_id=?
                    AND m.scope='workspace' AND m.status<>'tombstoned' AND {NOT_TOMBSTONED}
                    ORDER BY m.updated_at DESC,m.id""", (workspace_id,)).fetchall()
                l0 = db.execute("""SELECT item_ids_json FROM memory_l0_snapshots
                    WHERE workspace_id=? AND invalidated_at IS NULL AND (? IS NULL OR conversation_id=?)
                    ORDER BY created_at DESC,epoch DESC,id DESC LIMIT 1""",
                    (workspace_id,conversation_id,conversation_id)).fetchone()
                forgotten = db.execute("""SELECT m.scope,m.title,m.summary,m.content
                    FROM memory_tombstones t JOIN memory_items m ON m.id=t.memory_id
                    WHERE m.workspace_id=? OR m.scope='global'""", (workspace_id,)).fetchall()
        except sqlite3.Error as error:
            raise MemoryFault('MEMORY_STORE_UNAVAILABLE', '记忆库暂不可用。', 503) from error
        signals = self._repeated_pitfalls(workspace_id, [row for row in rows
            if row['status']=='confirmed' and row['category']=='pitfall' and row['evidence_refs_json']!='[]'], 2)
        suppressed = sorted({value for row in forgotten for value in tuple(row)[1:] if value}, key=len, reverse=True)
        return ([_dto(row) for row in rows], set(json.loads(l0[0])) if l0 else set(), signals,
                suppressed, sum(row['scope']=='workspace' for row in forgotten))

    def get_or_compile_l0(self, workspace_id, conversation_id, *, budget_tokens=DEFAULT_BUDGET):
        with self._db(write=True) as connection:
            return compile_snapshot(connection,workspace_id,conversation_id,budget_tokens)

    def snapshot(self, workspace_id, conversation_id):
        if not self.path.exists():
            return None
        with self._db() as connection:
            return snapshot_dto(latest(connection,workspace_id,conversation_id))

    def preview_snapshot(self, workspace_id, *, scope='all', budget_tokens=DEFAULT_BUDGET):
        _filters(None,scope,1,1)
        with self._db() as connection:
            rendered, ids = render_snapshot(connection,workspace_id,budget_tokens,scope=scope)
        return {'itemIds':ids,'itemCount':len(ids),'renderedText':rendered,
                'tokenCount':token_count(rendered),'budgetTokens':budget_tokens,
                'sha256':hashlib.sha256(rendered.encode('utf-8')).hexdigest()}

    def invalidate_workspace(self, workspace_id):
        if self.path.exists():
            with self._db(write=True) as connection:
                connection.execute("""UPDATE memory_l0_snapshots SET invalidated_at=?,invalidated_reason='PERMISSION_REVOKED'
                    WHERE workspace_id=? AND invalidated_at IS NULL""", (utc_now(),workspace_id))

    def replay_visibility(self, workspace_id, enabled):
        if not self.path.exists():
            return set(), set(), set(), []
        with self._db() as connection:
            snapshots = {row[0] for row in connection.execute("""SELECT id FROM memory_l0_snapshots
                WHERE workspace_id=? AND invalidated_at IS NULL""", (workspace_id,))} if enabled else set()
            visible = connection.execute(f"""SELECT id,allow_l0_injection,allow_tool_retrieval FROM memory_items m
                WHERE {VISIBLE} AND m.status='confirmed' AND {NOT_TOMBSTONED}""",(workspace_id,)).fetchall() if enabled else []
            deltas = {row['id'] for row in visible if row['allow_l0_injection']}
            tools = {row['id'] for row in visible if row['allow_tool_retrieval']}
            suppressed = connection.execute(f"""SELECT m.content,m.summary,m.title FROM memory_items m WHERE {VISIBLE} AND
                (m.status='tombstoned' OR (?=0 AND m.status IN ('confirmed','superseded')))
                AND NOT EXISTS (SELECT 1 FROM memory_items active WHERE active.scope=m.scope
                AND active.workspace_id=m.workspace_id AND active.content_sha256=m.content_sha256
                AND active.status='confirmed' AND (active.allow_l0_injection=1 OR active.allow_tool_retrieval=1) AND ?=1)""",
                (workspace_id,enabled,enabled))
            texts = set()
            for content, summary, title in suppressed:
                texts.update(filter(None, (content, summary)))
                title_key = ''.join(_normalized(title).split())
                if len(title_key) >= 6 and title_key not in _GENERIC_TITLES:
                    texts.add(title)
            texts = sorted(texts,key=lambda text:(-len(text),text))
            return snapshots,deltas,tools,texts

    def list(self, workspace_id, *, status=None, category=None, scope='all'):
        _filters(category,scope,1,1)
        if status is not None and status not in _STATES:
            raise MemoryFault('MEMORY_QUERY_INVALID','记忆状态无效。')
        with self._db() as connection:
            rows = connection.execute(f"""SELECT m.* FROM memory_items m WHERE {VISIBLE}
                AND (?='all' OR m.scope=?) AND (? IS NULL OR m.category=?)
                AND m.status<>'tombstoned' ORDER BY m.updated_at DESC,m.id""",
                (workspace_id,scope,scope,category,category)).fetchall()
            counts = connection.execute(f"""SELECT count(*) AS total,
                sum(m.status='confirmed') AS confirmed,sum(m.status IN ('candidate','conflict_pending')) AS pending,
                sum(m.hit_count) AS hits,sum(m.status='tombstoned') AS tombstones FROM memory_items m WHERE {VISIBLE}""",
                (workspace_id,)).fetchone()
            snapshots = connection.execute("""SELECT coalesce(avg(token_count),0),sum(epoch>1)
                FROM memory_l0_snapshots WHERE workspace_id=?""", (workspace_id,)).fetchone()
        confirmed, pending = [], []
        by_key = {(row['scope'],row['workspace_id'],row['conflict_key']):row for row in rows
                  if row['status']=='confirmed' and row['conflict_key']}
        for row in rows:
            if row['status'] in ('candidate','conflict_pending'):
                item = _dto(row)
                if old := by_key.get((row['scope'],row['workspace_id'],row['conflict_key'])):
                    item['conflictWith'] = _dto(old,full=False)
                pending.append(item)
            elif status == row['status'] or status is None and row['status'] == 'confirmed':
                confirmed.append(_dto(row))
        if status in ('candidate','conflict_pending'):
            pending = [row for row in pending if row['status']==status]
        signals = self.find_repeated_pitfall_signals(workspace_id)
        return {'items':confirmed,'pending':pending,'tombstoneCount':counts['tombstones'] or 0,
                'pitfallSignals':signals,'metrics':{'totalItems':counts['total'],
                'confirmedCount':counts['confirmed'] or 0,'pendingCount':counts['pending'] or 0,
                'averageL0Tokens':round(snapshots[0],2),'l0Rebuilds':snapshots[1] or 0,
                'retrievalHits':counts['hits'] or 0}}
