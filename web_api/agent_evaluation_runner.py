"""Execute baseline and candidate instructions on identical isolated inputs.

No original task action, browser operation or output write is replayed. This is a
new development comparison, not an unseen research experiment.
"""
from pathlib import Path
from uuid import uuid4

from .agent_evaluation_inputs import capture_inputs, file_key
from .agent_store import digest
from .agent_workspace import root_identity, relative_path
from .schemas import ApiError, no_redirected_parents


def evaluate_candidate(service, request):
    from .agent_evaluation_cache import fingerprint, lookup, remember, harness_identity
    check_current=lambda: service.evolution.assert_cycle_current(request['workspaceId'],request['cycleId'])
    check_current()
    workspace=service.workspaces.get(request['workspaceId'])
    if request.get('experienceId'):
        from .agent_experience import load_inputs
        materials,sources,history,source=load_inputs(service,request['workspaceId'],request['experienceId'])
    else:
        materials,sources,history,source=capture_inputs(service,workspace['id'],request['sourceTurnId'],check_current)
    execution=service.execution.policy(workspace['id'])
    result = {}
    arms = [('REFERENCE', request['referenceSkill'], 'referenceTurnId'),
            ('CANDIDATE', request['candidateSkill'], 'candidateTurnId')]
    excluded = []
    if request.get('includeNoSkill'):
        # Prior conversations may already contain instructions from use_skill.
        # Retain those inputs for the original comparison and omit the third arm.
        instructions = {' '.join(skill['instructions'].split()).casefold() for _, skill, _ in arms}
        def contains_skill(text):
            content = ' '.join(text.split()).casefold()
            return any(instruction and instruction in content for instruction in instructions)

        if history:
            result['noSkillUnavailable'] = 'HISTORY_MAY_CONTAIN_SKILL'
        elif contains_skill(request['prompt']):
            result['noSkillUnavailable'] = 'PROMPT_CONTAINS_SKILL'
        else:
            skill_inputs = [row for row in materials
                            if Path(row['path']).name.casefold() == 'skill.md'
                            or contains_skill(row['data'].decode('utf-8'))]
            protected = {file_key('workspace', path) for path in execution.get('protectedPaths', [])}
            if any(file_key(row['sourceId'],row['path']) in protected for row in skill_inputs):
                result['noSkillUnavailable'] = 'SKILL_INPUT_IS_PROTECTED'
            else:
                excluded = skill_inputs
                materials = [row for row in materials if row not in excluded]
                arms.append(('NO_SKILL', None, 'noSkillTurnId'))
    snapshot_manifest=[{k:v for k,v in m.items() if k!='data'} for m in materials]
    service.store.append('evaluation_snapshot',{'cycleId':request['cycleId'],'inputs':snapshot_manifest,
        'harnessSha256':harness_identity(),
        'manifestSha256':digest(snapshot_manifest),'contextSha256':digest(history),
        'excludedSkillInputs':[{k:row[k] for k in ('sourceId','path','sha256')} for row in excluded],
        'scope':'ISOLATED_DEVELOPMENT_REPLAY'},workspace['id'],request['cycleId'])
    cache_key=fingerprint(service,request,materials,sources,history,execution,workspace)
    for role,skill,key in arms:
        check_current()
        if role=='REFERENCE':
            cached=lookup(service,workspace['id'],cache_key)
            if cached:
                result[key]=cached['payload']['turnId']
                service.store.append('reference_reuse',{'cacheId':cached['id'],'turnId':result[key],
                    'sourceTurnId':source['id'],'fingerprint':cache_key,
                    'savedModelRequests':cached['payload']['evidence']['cost']['modelRequests'],
                    'basis':'EXACT_FROZEN_CONDITIONS_AND_REVERIFIED_OUTPUT_BYTES'},workspace['id'],request['cycleId'])
                continue
        directory=service.store.directory/'agent-evaluations'/('eval_'+uuid4().hex)
        no_redirected_parents(directory)
        root=directory/'workspace'
        root.mkdir(parents=True,exist_ok=False)
        wid=service.store.append('workspace',{'name':'Skill comparison','path':str(root),
            'rootIdentity':root_identity(root),'policy':{'writeMode':'write','style':workspace['policy']['style']},
            'shareWithProvider':True,'internalEvaluation':True})['id']
        if execution['enabled']:
            service.store.append('execution_policy',{k:v for k,v in execution.items() if k!='id'},wid)
        mapped={'workspace':root}
        for origin in sources[1:]:
            material_root=directory/('source_'+uuid4().hex)
            material_root.mkdir()
            service.store.append('source',{'name':origin['name'],'kind':'knowledge','path':str(material_root),
                'rootIdentity':root_identity(material_root),'shareWithProvider':True},wid)
            mapped[origin['id']]=material_root
        for material in materials:
            check_current()
            target=mapped[material['sourceId']]/relative_path(material['path'])
            target.parent.mkdir(parents=True,exist_ok=True)
            no_redirected_parents(target)
            with target.open('xb') as stream:
                stream.write(material['data'])
        profile=request['profile']
        conversation=service.submit({'workspaceId':wid,'requestId':uuid4().hex,'prompt':request['prompt'],
            'profileId':profile['id'],'profileRevision':profile['revision']},
            evaluation={'cycleId':request['cycleId'],'role':role,'sourceTurnId':source['id']},forced_skill=skill,inline=True,
            context_messages=history)
        result[key]=conversation['turns'][0]['id']
        check_current()
        if execution['enabled'] and execution['checks']:
            verification=service.execution.verify(wid,result[key],cancelled=lambda:service.evolution.cycle_cancelled(request['cycleId']))
            service.store.append('evaluation_verification',verification,wid,result[key])
            check_current()
        if role=='REFERENCE':
            remember(service,workspace['id'],request['cycleId'],cache_key,result[key])
    return result
