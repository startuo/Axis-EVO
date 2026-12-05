"""Capture bounded evaluation material with its original workbench identity."""
import hashlib
import os
from pathlib import Path

from .agent_workspace import relative_path, MAX_FILE_BYTES
from .schemas import ApiError, no_redirected_parents


MAX_SNAPSHOT_BYTES=2*1024*1024


def file_key(source_id, path):
    # Windows aliases cannot become different evidence identities.
    return source_id, os.path.normcase(relative_path(path)).replace('\\', '/')


def capture_inputs(service, workspace_id, source_turn_id, check_current=lambda:None):
    check_current()
    source=service.store.get(source_turn_id,'turn')
    workspace=service.workspaces.get(workspace_id)
    if source['workspaceId']!=workspace['id']:
        raise ApiError('EVALUATION_SCOPE','原任务与工作区不一致。',409)
    source_events=list(service.store.iter_records(parent_id=source['id']))
    if source['payload'].get('images') or any(event['kind']=='tool_intent' and event['payload'].get('tool') in
            ('read_document', 'write_document') for event in source_events):
        raise ApiError('EVALUATION_MEDIA_CONTEXT_UNAVAILABLE',
            '原任务使用了图片或二进制文档，当前隔离对照无法重建同一输入；保留反馈。',409)
    if any(e['kind']=='file_operation' and e['payload']['operation'] in ('move_file','delete_file') for e in source_events):
        raise ApiError('EVALUATION_FILE_LIFECYCLE_UNAVAILABLE',
            '原任务包含文件移动或删除，当前演化比较未实现其完整重建；保留证据。',409)
    if any(event['kind']=='tool_intent' and event['payload'].get('tool') in
            ('browser_read','browser_snapshot') for event in source_events):
        # The evaluator deliberately has no live browser capability. Until a
        # captured-page adapter exists, omitting that input would be a different
        # task and cannot establish a fair automatic adoption comparison.
        raise ApiError('EVALUATION_WEB_CONTEXT_UNAVAILABLE',
            '原任务使用了网页材料，当前隔离对照尚不能重放该来源；保留反馈。',409)
    history=source['payload'].get('contextMessages')
    if history is None and len(service.store.records('turn',parent_id=source['parentId'],limit=2))>1:
        raise ApiError('EVALUATION_CONTEXT_UNAVAILABLE','此旧任务没有保留完整对话输入，不能自动重建对照。',409)
    history=history or []
    # Snapshot approved text with the same path fence used by live tools.
    materials=[]
    total=0
    sources=[{'id':'workspace','name':workspace['name'],'kind':'workspace'}]+[
        s for s in workspace['sources'] if s['enabled'] and s['kind']=='knowledge']
    for origin in sources:
        check_current()
        listing=service.workspaces.files(workspace['id'],origin['id'])
        if listing['truncated']:
            raise ApiError('EVALUATION_INPUT_LIMIT','材料过多，无法建立完整的有界对照副本。',409)
        for item in listing['files']:
            check_current()
            material=service.workspaces.read(workspace['id'],origin['id'],item['path'],max_chars=MAX_FILE_BYTES)
            if material.get('truncated'):
                raise ApiError('EVALUATION_INPUT_LIMIT','材料超过当前完整对照读取范围，未使用截断内容评价。',409)
            data=material['content'].encode('utf-8')
            # BOM/encoding changes cannot silently become original byte evidence.
            if hashlib.sha256(data).hexdigest()!=material['sha256']:
                raise ApiError('EVALUATION_ENCODING','此材料需要保持原始编码后再评价。',409)
            total+=len(data)
            if total>MAX_SNAPSHOT_BYTES:
                raise ApiError('EVALUATION_INPUT_LIMIT','对照材料超过2MiB。',409)
            materials.append({'sourceId':origin['id'],'path':item['path'],'data':data,'sha256':material['sha256']})
    # Restore the pre-task content of files that this source task changed. A new
    # output is omitted, so neither evaluator can copy the already-solved answer.
    restored=set()
    for artifact in (event for event in source_events if event['kind']=='artifact'):
        payload=artifact['payload']
        key=file_key('workspace',payload['path'])
        if key in restored:
            continue
        restored.add(key)
        materials=[m for m in materials if file_key(m['sourceId'],m['path'])!=key]
        if payload['previousSha256']:
            directory=Path(payload['directory'])
            if not directory.is_relative_to(service.store.directory/'agent-files'):
                raise ApiError('EVALUATION_INPUT_INTEGRITY','原文件版本来源无法核对。',409)
            backup=directory/'before.bin'
            no_redirected_parents(backup)
            data=backup.read_bytes()
            if len(data)>MAX_FILE_BYTES or hashlib.sha256(data).hexdigest()!=payload['previousSha256']:
                raise ApiError('EVALUATION_INPUT_INTEGRITY','原文件版本摘要不一致。',409)
            materials.append({'sourceId':'workspace','path':payload['path'],'data':data,'sha256':payload['previousSha256']})
    # Direct read facts catch input drift since the source task. Never call that
    # a like-for-like evaluation if the underlying material changed meanwhile.
    material_hashes={file_key(m['sourceId'],m['path']):m['sha256'] for m in materials}
    for result in source_events:
        if result['kind']=='artifact':
            data=result['payload']
            material_hashes[file_key('workspace',data['path'])]=data['sha256']
            continue
        if result['kind']!='tool_result':
            continue
        data=result['payload'].get('data') or {}
        # Search excerpts are model-visible source evidence too; requiring an
        # explicit read_file first would silently miss search-only input drift.
        observations=([data] if {'sourceId','path','sha256','content'}<=data.keys() else [])
        observations.extend(data.get('matches',[]))
        for observation in observations:
            if (not {'sourceId','path','sha256'}<=observation.keys()
                    or material_hashes.get(file_key(observation['sourceId'],observation['path']))!=observation['sha256']):
                raise ApiError('EVALUATION_INPUT_CHANGED','原任务输入已改变，停止自动对照。',409)
    if sum(len(m['data']) for m in materials)>MAX_SNAPSHOT_BYTES:
        raise ApiError('EVALUATION_INPUT_LIMIT','原始对照材料超过2MiB。',409)
    return materials,sources,history,source
