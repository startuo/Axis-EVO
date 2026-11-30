"""Line-delimited MCP JSON-RPC on stdin and stdout."""
import json

from .redaction import MemoryFault
from .snapshot import CATEGORIES


_VERSIONS = ('2025-11-25', '2025-06-18', '2025-03-26', '2024-11-05')
_MAX_LINE = 64 * 1024
_STRING = {'type':'string','minLength':1}


def _tool(name, description, properties, required=(), *, read_only=True, destructive=False):
    return {'name':name,'description':description,
        'inputSchema':{'type':'object','properties':properties,'required':list(required),'additionalProperties':False},
        'annotations':{'readOnlyHint':read_only,'destructiveHint':destructive,'openWorldHint':False}}


_TOOLS = {tool['name']:tool for tool in (
    _tool('memory_search','Search confirmed memories in the configured scope.',
          {'query':_STRING,'category':{'type':'string','enum':list(CATEGORIES)},
           'limit':{'type':'integer','minimum':1,'maximum':6}}, ('query',)),
    _tool('memory_read','Read one confirmed memory in the configured scope.', {'memoryId':_STRING}, ('memoryId',)),
    _tool('memory_l0_snapshot','Preview the permitted L0 projection without modifying existing snapshots.', {}),
    _tool('memory_propose','Submit a candidate for human review.',
          {'content':_STRING,'title':_STRING,'summary':_STRING,'conflictKey':_STRING,
           'category':{'type':'string','enum':list(CATEGORIES)}}, ('content',), read_only=False),
    _tool('memory_forget','Forget exactly one memory in the configured scope.',
          {'memoryId':_STRING,'reason':_STRING}, ('memoryId','reason'), read_only=False, destructive=True),
)}


def _call(store, workspace, scope, tool, args):
    schema = _TOOLS[tool]['inputSchema']
    fields = schema['properties']
    if isinstance(args,dict) and ('scope' in args or 'workspaceId' in args or 'workspace' in args):
        raise MemoryFault('MEMORY_ACCESS_DENIED','MCP 客户端的作用域由启动参数限定。',403)
    if type(args) is not dict or not args.keys() <= fields.keys() or not set(schema['required']) <= args.keys():
        raise MemoryFault('MEMORY_INPUT_INVALID','记忆工具参数无效。')
    for key,value in args.items():
        field = fields[key]
        if field['type'] == 'string' and (type(value) is not str or not value.strip()
                or 'enum' in field and value not in field['enum']):
            raise MemoryFault('MEMORY_INPUT_INVALID','记忆工具参数无效。')
        if field['type'] == 'integer' and (type(value) is not int or not field['minimum'] <= value <= field['maximum']):
            raise MemoryFault('MEMORY_INPUT_INVALID','记忆工具参数无效。')
    if tool == 'memory_search':
        return {'items':store.search(workspace,scope=scope,**args)}
    if tool == 'memory_read':
        return store.read(workspace,args['memoryId'],scope=scope)
    if tool == 'memory_l0_snapshot':
        return store.preview_snapshot(workspace,scope=scope)
    if tool == 'memory_forget':
        return store.forget(workspace,args['memoryId'],args['reason'],scope=scope)
    return store.remember(workspace, args['content'],scope=scope,source='external_mcp',
        title=args.get('title'),summary=args.get('summary'),category=args.get('category','fact'),
        conflict_key=args.get('conflictKey',''))


def _error(identity,code,message):
    return {'jsonrpc':'2.0','id':identity,'error':{'code':code,'message':message}}


def serve_mcp(store, workspace, scope, source, output, *, version):
    initialized = False
    while raw := source.readline(_MAX_LINE + 1):
        if len(raw) > _MAX_LINE:
            # Finish discarding this one frame without buffering the entire request.
            while raw and not raw.endswith(b'\n'):
                raw = source.readline(_MAX_LINE + 1)
            reply = _error(None,-32700,'MCP frame exceeds 64 KiB')
        else:
            try:
                request = json.loads(raw.decode('utf-8'))
            except (UnicodeDecodeError, ValueError, RecursionError):
                request = None
                reply = _error(None,-32700,'Parse error')
            else:
                reply = _error(None,-32600,'Invalid Request')
            if (type(request) is dict and request.get('jsonrpc') == '2.0'
                    and type(request.get('method')) is str and type(request.get('id')) in (str,int,type(None))):
                if 'id' not in request:
                    continue
                identity, method, params = request['id'],request['method'],request.get('params',{})
                if type(params) is not dict:
                    reply = _error(identity,-32602,'Invalid params')
                elif method == 'initialize' and not initialized:
                    requested = params.get('protocolVersion')
                    result = {'protocolVersion':requested if requested in _VERSIONS else _VERSIONS[0],
                              'capabilities':{'tools':{'listChanged':False}},
                              'serverInfo':{'name':'axis-memory','version':version}}
                    initialized = True
                    reply = {'jsonrpc':'2.0','id':identity,'result':result}
                elif method == 'ping':
                    reply = {'jsonrpc':'2.0','id':identity,'result':{}}
                elif not initialized:
                    reply = _error(identity,-32002,'Server not initialized')
                elif method == 'tools/list':
                    reply = {'jsonrpc':'2.0','id':identity,'result':{'tools':list(_TOOLS.values())}}
                elif method == 'tools/call':
                    tool = params.get('name')
                    if type(tool) is not str or tool not in _TOOLS:
                        reply = _error(identity,-32602,'Unknown tool')
                    else:
                        try:
                            result = _call(store,workspace,scope,tool,params.get('arguments',{}))
                            is_error = False
                        except MemoryFault as error:
                            result = {'error':{'code':error.code,'message':error.message}}
                            is_error = True
                        text = json.dumps(result,ensure_ascii=False)
                        reply = {'jsonrpc':'2.0','id':identity,'result':{'structuredContent':result,
                            'content':[{'type':'text','text':text}],'isError':is_error}}
                else:
                    reply = _error(identity,-32601,'Method not found')
        output.write((json.dumps(reply,ensure_ascii=False) + '\n').encode('utf-8'))
        output.flush()
