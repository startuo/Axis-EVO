"""Explicit, local Markdown export and read-only rule mounts."""
import hashlib
import json
import os
from pathlib import Path
import re
import stat
from uuid import uuid4

from .redaction import MemoryFault, redact_for_export, scan_sensitive_text
from .schema import checked_path
from .snapshot import NOT_TOMBSTONED, VISIBLE


_MARKER = 'managed_by: axis-memory'
_PROTECTED = {'.obsidian', '.claudian', '.codex', '.claude', '.dsh'}
_NOTE = re.compile(r'mem_[a-f0-9]{32}\.md\Z')
_MAX_BYTES = 128 * 1024


def _bad_path():
    return MemoryFault('MEMORY_VAULT_PATH', 'Vault 路径超出授权范围或含重定向。', 409)


def _root(vault):
    path = Path(os.path.abspath(vault))
    if _PROTECTED.intersection(part.casefold() for part in path.parts):
        raise _bad_path()
    checked_path(path)
    if not path.is_dir():
        raise _bad_path()
    return path


def _inside(root, raw):
    raw = Path(raw)
    if '..' in raw.parts:
        raise _bad_path()
    path = raw if raw.is_absolute() else root / raw
    if not path.is_relative_to(root) or any(part.startswith('.') for part in path.relative_to(root).parts):
        raise _bad_path()
    return checked_path(path)


def _read(root, path):
    path = _inside(root, path)
    info = path.lstat()
    if not stat.S_ISREG(info.st_mode):
        raise _bad_path()
    with path.open('rb') as stream:
        data = stream.read(_MAX_BYTES + 1)
    if len(data) > _MAX_BYTES:
        raise MemoryFault('MEMORY_VAULT_TOO_LARGE', 'Vault 文件超过 128 KiB。')
    try:
        return data, data.decode('utf-8-sig')
    except UnicodeDecodeError as error:
        raise MemoryFault('MEMORY_VAULT_ENCODING', 'Vault 规则须使用 UTF-8。') from error


def _managed(root, path, identity):
    _, text = _read(root, path)
    first, _, rest = text.partition('\n')
    frontmatter, close, _ = rest.partition('\n---\n')
    lines = frontmatter.splitlines()
    return first == '---' and bool(close) and _MARKER in lines and f'id: {json.dumps(identity)}' in lines


def _write(root, path, identity, text):
    path = _inside(root, path)
    if not path.exists():
        with path.open('x', encoding='utf-8', newline='\n') as output:
            output.write(text)
        return True
    if not _managed(root, path, identity):
        return False
    if _read(root, path)[1] == text:
        return True
    partial = _inside(root, path.with_name('axis-memory-' + uuid4().hex + '.partial'))
    try:
        with partial.open('x', encoding='utf-8', newline='\n') as output:
            output.write(text)
        if not _managed(root, path, identity):
            return False
        partial.replace(path)
    finally:
        partial.unlink(missing_ok=True)
    return True


def _markdown(identity, fields, body):
    values = {'id':identity, **fields}
    metadata = '\n'.join(f'{key}: {json.dumps(value,ensure_ascii=False)}' for key,value in values.items())
    return f'---\n{metadata}\n{_MARKER}\n---\n\n{body}\n'


def export_vault(store, workspace, scope, vault, *, directory='Axis-Memory-Export'):
    root = _root(vault)
    if Path(directory).is_absolute() or len(Path(directory).parts) != 1:
        raise _bad_path()
    target = _inside(root, directory)
    target.mkdir(exist_ok=True)
    written, withdrawn, skipped = [], [], []
    with store._db(write=True) as connection:
        visible = connection.execute(f"""SELECT m.*, {NOT_TOMBSTONED} AS eligible
            FROM memory_items m WHERE {VISIBLE} AND m.scope=? ORDER BY m.id""", (workspace,scope)).fetchall()
        entries = {}
        for row in visible:
            identity = row['id']
            note = target / (identity + '.md')
            if row['status'] == 'confirmed' and row['eligible'] and row['allow_vault_export']:
                title = ' '.join(redact_for_export(row['title']).split())
                fields = {key:redact_for_export(row[key]) for key in
                          ('scope','workspace_id','category','updated_at','content_sha256')}
                body = f'# {title}\n\n{redact_for_export(row["content"])}'
                if _write(root,note,identity,_markdown(identity,fields,body)):
                    written.append(identity)
                    entries[identity] = title
                else:
                    skipped.append(identity)
            elif _NOTE.fullmatch(note.name) and _inside(root,note).exists() and _managed(root,note,identity):
                _inside(root,note).unlink()
                withdrawn.append(identity)
        # Keep other workspaces' existing managed links without reading their contents into this result.
        links = []
        for note in sorted(target.iterdir()):
            if _NOTE.fullmatch(note.name) and _managed(root,note,note.stem):
                links.append(f'- [{entries.get(note.stem,note.stem)}]({note.name})')
        index = _markdown('axis-memory-index', {}, '# Axis Memory\n\n' + '\n'.join(links))
        index_written = _write(root,target / 'INDEX.md','axis-memory-index',index)
    return {'exportedIds':written,'withdrawnIds':withdrawn,'skippedIds':skipped,'indexWritten':index_written}


def _rules(root, source):
    source = _inside(root, source)
    if not source.is_dir():
        if source.suffix.casefold() != '.md':
            raise _bad_path()
        yield source
        return
    with os.scandir(source) as entries:
        children = sorted((Path(entry.path) for entry in entries if not entry.name.startswith('.')))
    for child in children:
        _inside(root,child)
        if child.is_dir() or child.suffix.casefold() == '.md':
            yield from _rules(root,child)


def import_vault_rules(store, workspace, scope, vault, source):
    root = _root(vault)
    imported, unchanged, blocked = [], 0, []
    for path in _rules(root,source):
        data, text = _read(root,path)
        if text.startswith('---\n') and _MARKER in text.split('\n---\n',1)[0].splitlines():
            continue
        digest = hashlib.sha256(data).hexdigest()
        try:
            scan_sensitive_text(text)
            if not text.strip():
                continue
            identity = os.path.normcase(str(path))
            key = hashlib.sha256(identity.encode('utf-8')).hexdigest()
            heading = next((line.lstrip('# ').strip() for line in text.splitlines() if line.startswith('# ')), path.stem)
            item = store.remember(workspace,text.strip()[:4096],scope=scope,category='constraint',
                source='vault_readonly',title=heading[:120],conflict_key='vault-rule-' + key,
                allow_l0_injection=False,allow_tool_retrieval=False,
                _vault_revision=(identity,digest))
        except MemoryFault as error:
            if error.code not in ('MEMORY_SECRET_BLOCKED','MEMORY_TOMBSTONE_BLOCKED'):
                raise
            blocked.append(error.code)
            continue
        if item is None:
            unchanged += 1
        else:
            imported.append(item['id'])
    return {'indexedIds':imported,'unchangedCount':unchanged,'blocked':blocked}
