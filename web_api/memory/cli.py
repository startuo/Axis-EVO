"""Local CLI for the shared memory database."""
import argparse
import json
import os
from pathlib import Path
import sys

from .mcp_server import serve_mcp
from .redaction import MemoryFault
from .schema import TARGET_SCHEMA_VERSION, checked_path
from .snapshot import CATEGORIES, DEFAULT_BUDGET
from .store import MemoryStore
from .vault_bridge import export_vault, import_vault_rules


class Parser(argparse.ArgumentParser):
    def error(self, message):
        raise MemoryFault('MEMORY_CLI_USAGE','参数无效，请运行 axis-memory --help。')


def _common(parser):
    options = {'default':argparse.SUPPRESS}
    parser.add_argument('--db',type=Path,**options)
    parser.add_argument('--workspace',**options)
    parser.add_argument('--scope',choices=('workspace','global'),**options)
    parser.add_argument('--json',action='store_true',**options)


def _parser():
    parser = Parser(prog='axis-memory',description='Axis-Evo 的本地记忆 CLI 与 stdio MCP 服务')
    _common(parser)
    commands = parser.add_subparsers(dest='command',required=True)
    for name in ('doctor','remember','forget','search','read','list','snapshot','export-vault','import-vault-rules','mcp'):
        command = commands.add_parser(name)
        _common(command)
        if name == 'remember':
            command.add_argument('content')
            command.add_argument('--title')
            command.add_argument('--summary')
            command.add_argument('--conflict-key',default='')
            command.add_argument('--category',choices=CATEGORIES,default='fact')
            command.add_argument('--allow-vault-export',action='store_true')
        elif name == 'search':
            command.add_argument('query')
            command.add_argument('--limit',type=int,default=6)
            command.add_argument('--category',choices=CATEGORIES)
        elif name in ('read','forget'):
            command.add_argument('memory_id')
            if name == 'forget':
                command.add_argument('--reason',default='USER_FORGOT')
        elif name == 'snapshot':
            command.add_argument('--budget',type=int,default=DEFAULT_BUDGET)
        elif name in ('export-vault','import-vault-rules'):
            command.add_argument('--vault',type=Path,required=True)
            if name == 'export-vault':
                command.add_argument('--directory',default='Axis-Memory-Export')
            else:
                command.add_argument('source',type=Path)
    return parser


def _doctor(store):
    with store._db() as connection:
        integrity = [row[0] for row in connection.execute('PRAGMA integrity_check')]
        version = connection.execute('PRAGMA user_version').fetchone()[0]
        bad_fts = connection.execute("""SELECT count(*) FROM (
            SELECT m.id FROM memory_items m LEFT JOIN memory_fts f ON f.memory_id=m.id
            WHERE m.status='confirmed' GROUP BY m.id HAVING count(f.memory_id)<>1
            UNION ALL
            SELECT f.memory_id FROM memory_fts f LEFT JOIN memory_items m ON m.id=f.memory_id
            LEFT JOIN memory_tombstones t ON t.memory_id=f.memory_id
            WHERE m.status IS NULL OR m.status<>'confirmed' OR t.memory_id IS NOT NULL
            OR f.title<>m.title OR f.summary<>m.summary OR f.content<>m.content)""").fetchone()[0]
        fk_ok = connection.execute('PRAGMA foreign_key_check').fetchone() is None
    directory = checked_path(store.path.parent / 'backups')
    backups = [checked_path(path).name for path in sorted(directory.glob('memory-v*-*.sqlite3'))]
    return {'ok':integrity==['ok'] and fk_ok and not bad_fts and version==TARGET_SCHEMA_VERSION,
            'schemaVersion':version,'integrity':integrity,'foreignKeysOk':fk_ok,
            'ftsConsistent':not bad_fts,'backups':backups}


def _run(args, store, workspace, scope):
    match args.command:
        case 'doctor':
            return _doctor(store)
        case 'remember':
            return store.remember(workspace,args.content,scope=scope,title=args.title,summary=args.summary,
                category=args.category,conflict_key=args.conflict_key,allow_vault_export=args.allow_vault_export)
        case 'forget':
            return store.forget(workspace,args.memory_id,args.reason,scope=scope)
        case 'search':
            return {'items':store.search(workspace,args.query,scope=scope,category=args.category,limit=args.limit)}
        case 'read':
            return store.read(workspace,args.memory_id,scope=scope)
        case 'list':
            result = store.list(workspace,scope=scope)
            return {'items':result['items'],'pending':result['pending']}
        case 'snapshot':
            return store.preview_snapshot(workspace,scope=scope,budget_tokens=args.budget)
        case 'export-vault':
            return export_vault(store,workspace,scope,args.vault,directory=args.directory)
        case 'import-vault-rules':
            return import_vault_rules(store,workspace,scope,args.vault,args.source)


def _emit(value):
    sys.stdout.buffer.write((json.dumps(value,ensure_ascii=False) + '\n').encode('utf-8'))


def main(argv=None):
    try:
        args = _parser().parse_args(argv)
        workspace = getattr(args,'workspace',None)
        scope = getattr(args,'scope','workspace' if workspace else 'global')
        if scope == 'workspace' and (not workspace or len(workspace) > 128 or workspace.isspace()):
            raise MemoryFault('MEMORY_CLI_USAGE','工作区作用域要求 --workspace。')
        workspace = workspace if scope == 'workspace' else 'standalone-global'
        local = Path(os.environ.get('LOCALAPPDATA') or Path.home() / '.local/share')
        store = MemoryStore(local / 'Axis-Evo/Preview/data',db_path=getattr(args,'db',None))
        if args.command == 'mcp':
            from ..release_meta import RELEASE
            serve_mcp(store,workspace,scope,sys.stdin.buffer,sys.stdout.buffer,version=RELEASE['version'])
            return 0
        result = _run(args,store,workspace,scope)
        _emit(result)
        return 0 if result.get('ok',True) else 1
    except MemoryFault as error:
        envelope = {'error':{'code':error.code,'message':error.message}}
    except OSError:
        envelope = {'error':{'code':'MEMORY_IO_ERROR','message':'无法完成本地文件操作。'}}
    _emit(envelope)
    return 1
