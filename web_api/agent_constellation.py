"""Workspace-scoped, evidence-backed projection of the existing ledgers."""
from collections import defaultdict
from datetime import datetime, timezone
from difflib import unified_diff
import re

from .agent_skill_audit import read_skill_audit
from .agent_experience import tool_incidents
from .agent_skill_gate import SUCCESS
from .agent_skill_triage import token_count
from .agent_store import digest
from .memory.redaction import MemoryFault, redact_for_export
from .schemas import ApiError


def _text(value, suppressed, limit=4096):
    if not value:
        return ''
    for text in suppressed:
        value = re.sub(re.escape(text), '[已隐藏]', value, flags=re.IGNORECASE)
    try:
        value = redact_for_export(value)
    except MemoryFault:
        return '[已隐藏]'
    return value[:limit]


def _cycles(service, wid, skills):
    items = []
    for cycle in service.evolution.list_cycles(wid):
        skill = skills.get(cycle['skillId'])
        if skill is None:
            continue
        ledger = cycle['simLedger']
        action = ledger['action']
        measured = ledger['measuredOutcome']
        adoption = any(fact['kind']=='skill_adoption' for fact in cycle['facts'])
        archived = any(fact['kind']=='skill_archive' for fact in cycle['facts'])
        result = cycle['result'] or {}
        recommended = (result.get('action') == 'RETIRE' and 'RETIRE_RECOMMENDED' in result['reasons']
                       and not archived and not skill.get('archived'))
        pending = (cycle['status']=='RUNNING' or (not adoption and not skill.get('archived')
            and (recommended or action in ('PRUNE','REFINE') and measured.get('eligible') is True)))
        tokens = ledger['tokenChange']
        if tokens is None and result.get('candidate'):
            draft = next((fact['payload'] for fact in cycle['facts'] if fact['kind']=='skill_candidate_intent'),None)
            if draft:
                tokens = {'beforeTokens':token_count(draft['referenceSkill']['instructions']),
                          'afterTokens':token_count(draft['draft']['instructions'])}
        if tokens:
            tokens = {key:tokens[key] for key in ('beforeTokens','afterTokens')}
        checks = [*measured.get('checks',()), *measured.get('commandChecks',())]
        no_skill = measured.get('noSkill') or {}
        judge = measured.get('positionJudge') or {}
        items.append({'id':cycle['id'], 'kind':'evolution_cycle', 'skillId':cycle['skillId'],
            'status':'ADOPTED' if adoption else 'ARCHIVED' if archived else cycle['status'],
            'action':action, 'pending':pending, 'retireRecommended':recommended, 'tokens':tokens,
            'canPrune':pending and action=='PRUNE' and measured.get('eligible') is True,
            'candidateVersion':(result.get('candidate') or {}).get('version'),
            'outcome':{'status':measured['status'], 'total':len(checks),
                'reasons':measured.get('reasons', ()),
                'referencePassed':sum(check.get('referencePassed') is True for check in checks),
                'candidatePassed':sum(check.get('candidatePassed') is True for check in checks),
                'noSkillPassed':no_skill.get('passed'), 'noSkillTotal':no_skill.get('total'),
                'positionStatus':judge.get('status'), 'forward':judge.get('forward'), 'reverse':judge.get('reverse')},
            'rejectedInvariant': action=='REJECT' and (ledger['triage'] or {}).get('category')=='INVARIANT_CONFLICT'})
    return items


def _turn_skill_uses(store, wid, turn_id):
    return {row['payload']['skillId']:row['payload']['version']
        for row in store.records('skill_use', workspace_id=wid, parent_id=turn_id, limit=100)}


def _audit_sources(service, wid, skills, audited, suppressed):
    eligible = {sid for sid, skill in skills.items() if not skill.get('archived')
                and sid in audited and audited[sid]['healthStatus'] != 'LEAN'}
    if not eligible:
        return {}
    matches, checked = defaultdict(list), {}
    for use in reversed(service.store.records('skill_use', workspace_id=wid, limit=256)):
        sid, tid = use['payload']['skillId'], use['parentId']
        if sid not in eligible or len(matches[sid]) >= 4 or use['payload']['version'] != skills[sid]['version']:
            continue
        if tid not in checked:
            row = service.store.get(tid, 'turn')
            checked[tid] = None
            if not row['payload'].get('evaluation') and service._status(tid) in SUCCESS:
                task = service.turn(tid)
                if any(artifact.get('verified') for artifact in task['artifacts']) and not any(
                        not incident['recoveredAdmission'] for incident in tool_incidents(task)):
                    label = _text(task['prompt'].splitlines()[0], suppressed, 80) or '已核对任务'
                    checked[tid] = {'turnId':tid,'label':label}
        if checked[tid] and checked[tid] not in matches[sid]:
            matches[sid].append(checked[tid])
    return matches


def _version_id(skill_id, version):
    return f'{skill_id}:v{version}'


def _skill_versions(service, wid, skill, by_cycle, suppressed, add_edge):
    sid = skill['skillId']
    versions = service.evolution.list_versions(wid, sid, include_graph=True)['versions']
    cards = {item['version']:item for item in versions}
    chain = []
    for item in reversed(versions):
        version = item['version']
        previous = item['parentVersion']
        before = cards.get(previous)
        diff = ''
        if before:
            add_edge('SKILL_EVOLVED_TO', _version_id(sid, previous), _version_id(sid, version),
                     by_cycle.get(item['cycleId'], {}).get('action'))
            old = _text(before['instructions'],suppressed,128*1024)
            new = _text(item['instructions'],suppressed,128*1024)
            diff = '\n'.join(unified_diff(old.splitlines(), new.splitlines(),
                                          fromfile=f'v{previous}', tofile=f'v{version}', lineterm=''))
        chain.append({'id':_version_id(sid, version), 'kind':'skill_version', 'skillId':sid,
            'label':f'v{version}', 'version':version, 'preferred':item['preferred'],
            'tokens':token_count(item['instructions']), 'diff':_text(diff,suppressed,12000),
            'cycleId':item['cycleId']})
    return chain


def read_constellation(service, workspace, params):
    wid = workspace['id']
    if workspace.get('internalEvaluation'):
        raise ApiError('AGENT_RECORD_MISSING', '工程记录不存在。', 404)
    conversation = params.get('conversationId')
    if params.get('summary','false') not in ('true','false'):
        raise ApiError('INVALID_QUERY', '摘要模式参数无效。')
    if conversation and service.store.get(conversation,'conversation')['workspaceId'] != wid:
        raise ApiError('AGENT_RECORD_MISSING', '工程会话不存在。', 404)
    memories, l0, signals, suppressed, tombstones = service.memory.constellation(wid, conversation)
    skill_rows = {skill['skillId']:skill for skill in service.evolution.list_skills(wid)}
    cycles = _cycles(service, wid, skill_rows)
    by_cycle = {cycle['id']:cycle for cycle in cycles}
    by_skill = defaultdict(list)
    for cycle in cycles:
        by_skill[cycle['skillId']].append(cycle)
    stats = {'skills':len(skill_rows), 'activeSkills':sum(not skill.get('archived') for skill in skill_rows.values()),
        'totalTokensSaved':sum(max(0, cycle['tokens']['beforeTokens']-cycle['tokens']['afterTokens'])
            for cycle in cycles if cycle['status']=='ADOPTED' and cycle['tokens']),
        'misleadingRejected':sum(cycle['rejectedInvariant'] for cycle in cycles),
        'memories':sum(item['status']=='confirmed' for item in memories),
        'l0Count':sum(item['id'] in l0 for item in memories), 'pitfallSignals':len(signals),
        'pendingCycles':sum(cycle['pending'] for cycle in cycles),
        'pendingMemories':sum(item['status'] in ('candidate','conflict_pending') for item in memories),
        'tombstoneCount':tombstones}
    activated = {}
    if conversation:
        for turn in service.store.records('turn', workspace_id=wid, parent_id=conversation, limit=100):
            activated.update(_turn_skill_uses(service.store, wid, turn['id']))
    result = {'workspaceId':wid, 'generatedAt':datetime.now(timezone.utc).isoformat(), 'stats':stats,
        'activeInConversation':[{'skillId':sid, 'label':_text(skill_rows[sid]['name'],suppressed,140),
            'version':version} for sid,version in activated.items() if sid in skill_rows],
        'nodes':[], 'edges':[]}
    if params.get('summary') == 'true':
        return result

    nodes = {}
    edges = {}
    def add_edge(kind, source, target, action=None):
        edges[kind,source,target] = {'kind':kind,'source':source,'target':target,'action':action}

    audit = read_skill_audit(service, workspace, imported=skill_rows.values())
    result['discoveryTruncated'] = audit['truncated']
    audited = {row['id']:{key:row[key] for key in (
        'healthStatus','tokenCount','scaffoldingRatio','hardRuleCount','hardRuleDensity','conflict')}
        for row in audit['skills']}
    sources_for_audit = _audit_sources(service, wid, skill_rows, audited, suppressed)
    for material in audit['skills']:
        if material['imported']:
            continue
        source, path = material['sourceId'],material['path']
        label = _text(path,suppressed,140)
        if not label or '[已隐藏]' in label or _text(path,suppressed,len(path)) != path:
            continue
        node_id = material['id']
        nodes[node_id] = {'id':node_id,'kind':'skill_discovery','label':label,'sourceId':source,'path':path,
                          'audit':audited[node_id]}
        stats['skills'] += 1

    for sid,skill in skill_rows.items():
        related = by_skill[sid]
        chain = _skill_versions(service,wid,skill,by_cycle,suppressed,add_edge)
        nodes[sid] = {'id':sid,'kind':'skill','label':_text(skill['name'],suppressed,140),
            'skillId':sid,'version':skill['version'],'archived':bool(skill.get('archived')),'audit':audited.get(sid),
            'auditSources':sources_for_audit.get(sid, []),
            'retireRecommended':any(cycle['retireRecommended'] for cycle in related),
            'tokenDelta':sum(cycle['tokens']['afterTokens']-cycle['tokens']['beforeTokens']
                for cycle in related if cycle['status']=='ADOPTED' and cycle['tokens'])}
        for version in chain:
            nodes[version['id']] = version
            if version['preferred']:
                add_edge('SKILL_EVOLVED_TO',sid,version['id'])
        for cycle in related:
            nodes[cycle['id']] = {**cycle,'label':cycle['action'] or '演化周期'}
            target = _version_id(sid,cycle['candidateVersion']) if cycle['candidateVersion'] else sid
            add_edge('SKILL_EVOLVED_TO',cycle['id'],target,cycle['action'])

    active_memories = {item['id']:item for item in memories}
    for mid,item in active_memories.items():
        nodes[mid] = {'id':mid,'kind':'memory','label':_text(item['title'],suppressed,140),
            'summary':_text(item['summary'],suppressed), 'content':_text(item['content'],suppressed),
            'category':item['category'],'status':item['status'],'l0':mid in l0}
        if item['supersedesId'] in active_memories:
            add_edge('MEMORY_SUPERSEDES',mid,item['supersedesId'])

    for signal in signals:
        mid = signal['memoryId']
        for ref in signal['evidenceRefs']:
            witness = service.store.get(ref['id'], ref['kind'])
            if witness['workspaceId'] != wid or witness['parentId'] != ref['turnId']:
                continue
            payload = witness['payload']
            # Only link an explicit Skill attribution or an unambiguous actual use.
            used = _turn_skill_uses(service.store,wid,ref['turnId'])
            skill_id = payload.get('skillId') if ref['kind']=='agent_feedback' else None
            if not skill_id and len(used)==1:
                skill_id = next(iter(used))
            turn = service.store.get(ref['turnId'],'turn')
            detail = payload.get('comment') if ref['kind']=='agent_feedback' else payload.get('message')
            nodes[ref['id']] = {'id':ref['id'],'kind':'evidence',
                'label':'用户负反馈' if ref['kind']=='agent_feedback' else '工具失败回执',
                'status':_text(ref['status'],suppressed,64),'detail':_text(detail,suppressed),
                'turnId':ref['turnId'],'conversationId':turn['parentId'],
                'skillId':skill_id if skill_id in skill_rows and skill_id in used else None,
                'triageReady':service._status(ref['turnId']) in SUCCESS}
            add_edge('EVIDENCE_BACKS_MEMORY',ref['id'],mid)
            if nodes[ref['id']]['skillId']:
                add_edge('PITFALL_TRIGGERS_SKILL',mid,skill_id)
    for pair in audit['overlapPairs']:
        source, target = pair['source'], pair['target']
        edges['SKILL_TRIGGER_OVERLAP',source,target] = {
            'kind':'SKILL_TRIGGER_OVERLAP','source':source,'target':target,'action':None,
            'similarity':pair['similarity'],'keywords':[_text(word,suppressed,48) for word in pair['keywords']]}
    result['nodes'] = list(nodes.values())
    result['edges'] = [edge for edge in edges.values() if edge['source'] in nodes and edge['target'] in nodes]
    return result
