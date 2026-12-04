"""Offline, workspace-scoped Skill health observations."""

import re
import unicodedata
from pathlib import Path, PurePosixPath

from .agent_skill_triage import token_count
from .agent_store import _path_key, digest
from .agent_workspace import fail
from .schemas import ApiError, no_redirected_parents

MAX_SKILL_BYTES = 128 * 1024
MAX_SKILLS = 512
MAX_OVERLAPS = 4096
DEFAULT_THRESHOLD = .45
_HARD_RULE = re.compile(
    r'\b(?:must|never|shall|required|gate|invariant|forbid(?:den)?|do not|only if|sha-?256|'
    r'idempotent|receipt|acceptance criteri[ao]|transaction|rollback)\b|必须|严禁|禁止|门禁|不可逆|仅当|回执|验收条件|校验', re.I)
_SCAFFOLD = re.compile(
    r'\b(?:first understand|understand (?:the|user)|review (?:the )?requirements|make (?:a )?plan|'
    r'analy[sz]e (?:the )?(?:task|context)|execute (?:the )?plan|verify (?:the )?result[su]?|'
    r'summarize (?:the )?(?:work|result|findings)|best practices|step by step|ensure quality|'
    r'check (?:the )?work|read the instructions|always be helpful)\b|'
    r'理解(?:任务|需求)|(?:制定|执行)计划|分析(?:任务|需求)|(?:检查|验证|总结|确认)结果|按步骤|最佳实践|保证质量|仔细阅读', re.I)
_WORDS = re.compile(r'[a-z][a-z0-9]+|[\u3400-\u9fff]+')
_STOP = {'the','and','for','with','this','that','when','use','using','skill','help','tools','tool',
         'are','can','from','how','into','work','workflows','workflow','功能','工具','技能','使用','用于'}


def _frontmatter(text, fallback):
    lines = text.splitlines()
    if not lines or lines[0].strip() != '---':
        return fallback, '', text
    end = next((index for index,line in enumerate(lines[1:81],1) if line.strip()=='---'), None)
    if end is None:
        return fallback, '', text
    fields = {}
    field = None
    for line in lines[1:end]:
        if match := re.match(r'^(name|description):\s*(.*)', line):
            field, value = match.groups()
            fields[field] = '' if value in ('>','|','>-','|-') else value.strip('"\'')
        elif field and line.startswith((' ', '\t')):
            fields[field] += ' ' + line.strip()
        else:
            field = None
    return fields.get('name','').strip() or fallback, fields.get('description','').strip(), '\n'.join(lines[end+1:])


def _score(text):
    seen, rules = set(), set()
    scaffold = tokens = 0
    for line in text.splitlines():
        normalized = re.sub(r'^\s*(?:[-*+]|\d+[.)]|#{1,6})\s+', '', line).strip().casefold()
        if not normalized or not re.search(r'\w', normalized):
            continue
        size = token_count(normalized)
        tokens += size
        if _HARD_RULE.search(normalized):
            rules.add(normalized)
        elif normalized in seen or _SCAFFOLD.search(normalized):
            scaffold += size
        seen.add(normalized)
    ratio = scaffold / max(1, tokens)
    status = ('RETIRE_CANDIDATE' if not rules and ratio >= .70 and tokens >= 12 else
              'BLOATED' if ratio >= .40 or tokens >= 2400 else 'LEAN')
    return {'scaffoldingRatio':round(ratio, 3), 'hardRuleCount':len(rules),
            'hardRuleDensity':round(len(rules)*100/max(1,tokens), 3), 'healthStatus':status}


def _trigger_features(text):
    features, keywords = set(), set()
    normalized = unicodedata.normalize('NFKC',text[:1800]).casefold()
    for word in _WORDS.findall(normalized):
        if word in _STOP:
            continue
        if word.isascii():
            stem = re.sub(r'(ing|ed|s)$', '', word) if len(word) > 5 else word
            keywords.add(stem)
            features.add('word:'+stem)
            features.update('en:'+stem[i:i+2] for i in range(len(stem)-1))
        else:
            grams = {word[i:i+2] for i in range(len(word)-1)} - _STOP
            keywords.update(grams)
            features.update('zh:'+gram for gram in grams)
    return features, keywords


def discovered_id(source, path):
    return 'discovered_' + digest([source,path])[:32]


def read_skill_audit(service, workspace, *, threshold=DEFAULT_THRESHOLD, imported=None):
    if workspace.get('internalEvaluation'):
        fail('AGENT_RECORD_MISSING', '工程记录不存在。', 404)
    if not .1 <= threshold <= 1:
        fail('INVALID_QUERY', '触发重叠阈值须在 0.1 到 1 之间。')
    wid = workspace['id']
    if imported is None:
        imported = service.evolution.list_skills(wid)
    archived = service.evolution.archived_sources(wid)
    known, rows, features = set(), [], {}
    incomplete = False
    skipped = 0

    def add(identifier, origin, instructions, fallback, *, archived_status=False, imported_status=False):
        nonlocal skipped
        if len(instructions.encode('utf-8')) > MAX_SKILL_BYTES:
            skipped += 1
            return
        source, path = origin
        name, description, body = _frontmatter(instructions, fallback)
        rows.append({'id':identifier,'sourceId':source,'path':path,'name':name[:128],'imported':imported_status,
                     'archived':archived_status,'tokenCount':token_count(instructions), **_score(body)})
        if not archived_status:
            features[identifier] = _trigger_features(name+' '+description)

    for skill in imported:
        source, path = skill['source']['sourceId'], skill['source']['path']
        known.add((source,_path_key(path)))
        try:
            resolver = service.workspaces.resolver(wid,source)
            no_redirected_parents(resolver.root / path)
        except (OSError,ValueError,ApiError):
            skipped += 1
            continue
        add(skill['skillId'],(source,path),skill['instructions'],skill['name'],
            archived_status=bool(skill.get('archived')),imported_status=True)

    sources = ['workspace', *(source['id'] for source in workspace['sources']
                             if source['enabled'] and source['kind']=='skills')]
    for source in sources:
        if len(rows)>=MAX_SKILLS:
            incomplete = True
            break
        try:
            listing = service.workspaces.files(wid,source)
        except (OSError,ValueError,ApiError):
            incomplete = True
            continue
        incomplete |= listing['truncated']
        for item in listing['files']:
            path = item['path']
            key = (source,_path_key(path))
            if PurePosixPath(path).name.casefold()!='skill.md' or key in known or key in archived:
                continue
            if len(rows)>=MAX_SKILLS:
                incomplete = True
                break
            if item['sizeBytes']>MAX_SKILL_BYTES:
                skipped += 1
                continue
            try:
                material = service.workspaces.read_material(wid,source,path,suffixes={'.md'},limit=MAX_SKILL_BYTES)
                instructions = material[1].decode('utf-8-sig')
                service.runtime.providers.check_text(instructions)
            except (OSError,ValueError,ApiError):
                skipped += 1
                continue
            add(discovered_id(source,path),(source,path),instructions,
                PurePosixPath(path).parent.name or Path(path).stem)

    pairs, conflicts = [], set()
    ids = sorted(features)
    for index,left in enumerate(ids):
        left_features,left_words = features[left]
        if not left_features:
            continue
        for right in ids[index+1:]:
            right_features,right_words = features[right]
            shared = left_features & right_features
            similarity = len(shared) / (len(left_features)+len(right_features)-len(shared))
            exact = left_words & right_words
            if similarity >= threshold and (exact or len(shared)>=4):
                conflicts.update((left,right))
                pairs.append({'source':left,'target':right,'similarity':round(similarity, 3),
                              'keywords':sorted(exact or {item[3:] for item in shared})[:8]})
    for row in rows:
        if row['id'] in conflicts:
            row['conflict'] = True
            if row['healthStatus']=='LEAN':
                row['healthStatus'] = 'CONFLICT_RISK'
        else:
            row['conflict'] = False
    pairs.sort(key=lambda item:(-item['similarity'],item['source'],item['target']))
    return {'workspaceId':wid,'threshold':threshold,'skills':rows,'overlapPairs':pairs[:MAX_OVERLAPS],
            'skippedCount':skipped,'truncated':incomplete or len(pairs)>MAX_OVERLAPS}
