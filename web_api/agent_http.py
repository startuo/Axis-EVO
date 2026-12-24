"""Agent routes run behind Runtime's existing Origin/session/CSRF boundary."""
from dataclasses import dataclass
from pathlib import PurePosixPath
from .agent_documents import MAX_DOCUMENT_BYTES, RAW_MIME, checked_raw_type, read_preview
from .agent_memory import memory_errors
from .schemas import ApiError
from .workbench_http import query_fields, query_integer


@dataclass(frozen=True)
class AgentFileResponse:
    data: bytes
    media_type: str
    download_name: str | None = None


def read_update(updater):
    if updater is None:
        from .release_meta import RELEASE
        return {'enabled':False,'currentVersion':RELEASE['version'],'available':False,'downloaded':False,
                'pending':False,'release':None,'applySupported':False}
    return updater.status()


def mutate_update(service,updater,tail,body):
    if updater is None:
        raise ApiError('UPDATER_DESKTOP_REQUIRED','更新仅在 Windows 桌面启动器中可用。',409)
    if tail not in (['check'],['download'],['apply']) or body != {}:
        raise ApiError('UPDATER_REQUEST_INVALID','更新操作无效。',400)
    action = tail[0]
    if action != 'apply' or not updater.apply_supported:
        return updater.perform(action)
    with service._lock:
        if service._active:
            raise ApiError('UPDATER_AGENT_BUSY','请等待当前任务结束后再更新。',409)
        return updater.perform(action)


def _read_fields(tail):
    if tail == ['harness-signals']:
        return {'days'}
    if len(tail) == 3 and tail[0] == 'conversations' and tail[2] == 'summary':
        return {'sinceSeq'}
    if len(tail) >= 3 and tail[0] == 'workspaces':
        suffix = tail[2:]
        if suffix == ['files']:
            return {'path'}
        if suffix == ['files', 'search']:
            return {'q'}
        if suffix == ['files', 'read']:
            return {'path', 'maxBytes'}
        if suffix == ['files', 'preview']:
            return {'path', 'sheet', 'startRow', 'rowCount', 'startPage', 'endPage', 'memberPath'}
        if suffix == ['files', 'raw']:
            return {'path', 'sha256'}
        if suffix == ['git', 'status']:
            return {'optional'}
        if suffix == ['git', 'diff']:
            return {'path', 'staged'}
        if suffix == ['git', 'compare']:
            return {'base'}
        if suffix == ['git', 'log']:
            return {'limit'}
        if suffix == ['memory']:
            return {'status','category','scope'}
        if suffix == ['constellation']:
            return {'conversationId','summary'}
        if suffix == ['skills','audit']:
            return {'threshold'}
    if tail == ['browser', 'tabs']:
        return {'instanceId'}
    return set()


def read(service,tail,raw_query=''):
    values = query_fields(raw_query, _read_fields(tail))
    params = {key: field[0] for key, field in values.items()}
    if tail==['state']:
        return service.state()
    if tail == ['harness-signals']:
        from .harness_signals import summarize_data_dir
        days = query_integer(values, 'days', 7, 1, 90)
        return summarize_data_dir(service.store.directory, since_days=days)
    if tail == ['instructions', 'global']:
        return service.instructions.read()
    if len(tail)==2 and tail[0]=='conversations':
        return service.conversation(tail[1])
    if len(tail)==3 and tail[0]=='conversations' and tail[2]=='summary':
        cursor = query_integer(values, 'sinceSeq', 0, 0, 999_999_999)
        return service.conversation_summary(tail[1], cursor)
    if len(tail)==3 and tail[0]=='conversations' and tail[2]=='outputs':
        return service.conversation_outputs(tail[1])
    if len(tail)==3 and tail[0]=='conversations' and tail[2]=='memory-snapshot':
        cid = tail[1]
        record = service.store.get(cid,'conversation')
        wid = record['workspaceId']
        if service.workspaces.get(wid).get('internalEvaluation'):
            raise ApiError('AGENT_RECORD_MISSING','工程会话不存在。',404)
        with memory_errors():
            return {'snapshot':service.memory.snapshot(wid,cid),'workspaceId':wid}
    if len(tail)==2 and tail[0]=='artifacts':
        return service.artifact_by_id(tail[1])
    if len(tail)==3 and tail[0]=='artifacts' and tail[2]=='download':
        row=service.store.get(tail[1],'artifact')
        service._public_turn_record(row)
        return AgentFileResponse(service.artifact_bytes(row), 'application/octet-stream', row['payload']['filename'])
    if len(tail)==2 and tail[0]=='events':
        return service.event_by_id(tail[1])
    if tail==['browser','status']:
        return service.browser.status()
    if tail==['browser','tabs']:
        if not params.get('instanceId'):
            raise ApiError('EDGE_REQUEST_REJECTED', '请明确选择 Edge 实例。')
        return service.browser.tabs(params)
    if len(tail)==2 and tail[0]=='turns':
        return service.turn(tail[1])
    if len(tail)==4 and tail[0]=='turns' and tail[2]=='images':
        media_type, data = service.turn_image(tail[1], tail[3])
        return AgentFileResponse(data, media_type)
    if len(tail)==3 and tail[0]=='turns' and tail[2]=='changes':
        from .agent_project import changes
        return changes(service,tail[1])
    if len(tail)>=3 and tail[0]=='workspaces':
        wid=tail[1]
        workspace=service.workspaces.get(wid)
        if tail[2:] == ['companion']:
            from .dispatch_bridge import companion_tasks
            return companion_tasks(service, wid)
        if tail[2:] == ['instructions']:
            return service.instructions.read(wid)
        if tail[2:] == ['skills','audit']:
            from .agent_skill_audit import DEFAULT_THRESHOLD, read_skill_audit
            try:
                threshold = float(params.get('threshold', DEFAULT_THRESHOLD))
            except ValueError:
                raise ApiError('INVALID_QUERY', '触发重叠阈值须为数值。') from None
            return read_skill_audit(service, workspace, threshold=threshold)
        if tail[2:] == ['constellation']:
            from .agent_constellation import read_constellation
            with memory_errors():
                return read_constellation(service, workspace, params)
        if tail[2:] == ['memory']:
            if workspace.get('internalEvaluation'):
                raise ApiError('AGENT_RECORD_MISSING','工程记录不存在。',404)
            with memory_errors():
                return service.memory.list(wid,**params)
        if tail[2:] in (['files','preview'], ['files','raw']) and workspace.get('internalEvaluation'):
            raise ApiError('AGENT_RECORD_MISSING','工程记录不存在。',404)
        if tail[2:]==['files','preview']:
            return read_preview(service.workspaces, wid, params.get('path',''), sheet=params.get('sheet'),
                start_row=query_integer(values,'startRow',1,1,1_048_576),row_count=query_integer(values,'rowCount',60,1,60),
                start_page=query_integer(values,'startPage',1,1,100_000), member_path=params.get('memberPath'),
                end_page=query_integer(values,'endPage',1,1,100_000) if 'endPage' in values else None)
        if tail[2:]==['files','raw']:
            meta, data=service.workspaces.read_material(wid, 'workspace', params.get('path',''),
                suffixes=RAW_MIME, limit=MAX_DOCUMENT_BYTES)
            if 'sha256' in params and meta['sha256'] != params['sha256']:
                raise ApiError('FILE_CHANGED','文件版本已更新，请重新读取预览。',409)
            return AgentFileResponse(data,checked_raw_type(PurePosixPath(meta['path']).suffix.lower(),data))
        if tail[2:]==['conversations']:
            return service.conversations(wid)
        if tail[2:]==['skills']:
            evolution = service.evolution
            with memory_errors():
                signals = (service.memory.find_repeated_pitfall_signals(wid)
                           if service.memory.path.exists() and not workspace.get('internalEvaluation') else [])
            return {'skills': evolution.list_skills(wid), 'cycles': evolution.list_cycles(wid),
                    'policy': evolution.get_policy(wid), 'pitfallSignals':signals}
        if len(tail) == 5 and tail[2] == 'skills' and tail[4] == 'versions':
            return service.evolution.list_versions(wid, tail[3])
        if tail[2:]==['files']:
            from .agent_project import list_directory
            return list_directory(service.workspaces, wid, params.get('path', ''))
        if tail[2:] == ['files','search']:
            from .agent_workspace import PREVIEW_SUFFIXES
            if workspace.get('internalEvaluation'):
                raise ApiError('AGENT_RECORD_MISSING', '工程记录不存在。', 404)
            query = params.get('q','').strip().casefold()
            if not 1 <= len(query) <= 160:
                raise ApiError('INVALID_QUERY', '请输入有效的文件名查询。')
            index = service.workspaces.files(wid, suffixes=PREVIEW_SUFFIXES)
            matches = [item['path'] for item in index['files'] if query in item['path'].casefold()]
            return {'paths':matches[:15], 'truncated':index['truncated'] or len(matches)>15}
        if tail[2:]==['files','read']:
            from .agent_project import preview_file
            maximum = query_integer(values, 'maxBytes', 262_144, 1, 2_000_000)
            return preview_file(service.workspaces, wid, params.get('path', ''), maximum)
        if len(tail) == 4 and tail[2] == 'git' and tail[3] in ('status', 'diff', 'branch', 'compare', 'log'):
            from .agent_git import user_git
            if 'staged' in params:
                if params['staged'] not in ('true', 'false'):
                    raise ApiError('INVALID_QUERY', '暂存区参数需为 true 或 false。')
                params['staged'] = params['staged'] == 'true'
            if tail[3] == 'log':
                params['limit'] = query_integer(values, 'limit', 20, 1, 100)
            optional = params.pop('optional', '0')
            if optional not in ('0','1'):
                raise ApiError('INVALID_QUERY', '可选查询参数无效。')
            try:
                return user_git(service, wid, tail[3], params)
            except ApiError as error:
                if optional == '1' and error.code == 'GIT_REPOSITORY_REQUIRED':
                    return {'available':False, 'code':error.code}
                raise
        if tail[2:]==['execution']:
            return {
                'policy': service.execution.public_policy(wid),
                'environment': service.execution.runner.status(),
                'hostEnvironment': service.execution.host_runner.status(),
            }
        if tail[2:]==['evolution']:
            return {'policy':service.evolution.get_policy(wid),'cycles':service.evolution.list_cycles(wid)}
    raise ApiError('ROUTE_NOT_FOUND','Agent 查询不存在。',404)


def mutate(service,tail,body):
    if tail==['workspaces']:
        return service.create_workspace(body)
    if tail==['turns']:
        return service.submit(body)
    if len(tail)==3 and tail[0]=='turns':
        if tail[2]=='feedback':
            return service.feedback(tail[1],body)
        if tail[2]=='cancel':
            return service.cancel(tail[1],body)
        if tail[2]=='stall-resolution':
            return service.resolve_stall(tail[1],body)
    if len(tail)>=3 and tail[0]=='workspaces':
        wid=tail[1]
        workspace=service.workspaces.get(wid)
        if len(tail) == 5 and tail[2] == 'turns' and tail[4] == 'dispatch-decision':
            return service.approvals.decide(service, wid, tail[3], body)
        if len(tail) == 5 and tail[2] == 'turns' and tail[4] == 'command-decision':
            return service.command_approvals.decide(service, wid, tail[3], body)
        if tail[2] == 'memory':
            if workspace.get('internalEvaluation'):
                raise ApiError('AGENT_RECORD_MISSING','工程记录不存在。',404)
            with service._lock, memory_errors():
                return _mutate_memory(service.memory,wid,tail[3:],body)
        if tail[2:]==['settings']:
            return service.settings(wid,body)
        if tail[2:]==['execution']:
            return service.execution.configure(wid,body)
        if tail[2:]==['skills','import'] and body.keys() <= {'sourceId', 'path'} and 'path' in body:
            source_id = body.get('sourceId', 'workspace')
            material = service.workspaces.read(wid, source_id, body['path'], max_chars=128*1024)
            if material['truncated']:
                raise ApiError('AGENT_SKILL_LIMIT', 'Skill 来源超过允许的完整读取范围。', 413)
            return service.evolution.import_skill(wid, source_id, material['path'],
                                                   material['content'], material['sha256'])
        if len(tail) == 4 and tail[2] == 'git' and tail[3] in ('stage', 'unstage', 'revert', 'commit'):
            from .agent_git import user_git
            return user_git(service, wid, tail[3], body)
        if tail[2:]==['evolution','rollback']:
            return service.evolution.rollback(wid,body)
        if tail[2:]==['evolution','archive']:
            return service.evolution.archive(wid,body)
        if tail[2:]==['evolution','prune']:
            if workspace.get('internalEvaluation'):
                raise ApiError('AGENT_RECORD_MISSING', '工程记录不存在。', 404)
            return service.evolution.approve_prune(wid,body)
        if tail[2:]==['sources']:
            with service._lock:
                return service.workspaces.add_source(wid,body)
        if len(tail)==5 and tail[2]=='sources' and tail[4]=='revoke' and body=={}:
            with service._lock:
                return service.workspaces.revoke_source(wid,tail[3])
        if tail[2:]==['evolution','policy']:
            return service.evolution.set_policy(wid,body)
    raise ApiError('ROUTE_NOT_FOUND','Agent 操作不存在。',404)


def _mutate_memory(store, wid, suffix, body):
    if type(body) is not dict:
        raise ApiError('MEMORY_INPUT_INVALID','记忆写入字段无效。')
    if not suffix:
        accepted = {'content':'content','title':'title','summary':'summary','category':'category',
            'scope':'scope','conflictKey':'conflict_key','evidenceRefs':'evidence_refs',
            'allowL0Injection':'allow_l0_injection','allowToolRetrieval':'allow_tool_retrieval',
            'allowVaultExport':'allow_vault_export'}
        if 'content' not in body or not body.keys() <= accepted.keys():
            raise ApiError('MEMORY_INPUT_INVALID','记忆写入字段无效。')
        return store.remember(wid,source='user_ui',**{accepted[key]:value for key,value in body.items()})
    if len(suffix) == 2:
        mid, action = suffix
        if action == 'policy':
            return store.policy(wid,mid,body)
        if action == 'forget' and body.keys() <= {'reason'}:
            return store.forget(wid,mid,body.get('reason','USER_FORGOT'))
        if action == 'confirm' and not body:
            return store.confirm(wid,mid)
        if action == 'reject' and not body:
            return store.reject(wid,mid)
    raise ApiError('ROUTE_NOT_FOUND','记忆操作不存在。',404)
