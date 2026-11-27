"""Bounded triage based on observed output and fixed workspace constraints."""
import re

from .agent_skill_gate import _path_key, observed_check


def triage_feedback(feedback, task, previous, protected_paths):
    current = feedback['payload']
    checks = current['checks']
    evidence = []
    conflicts = []
    protected = {_path_key(path) for path in protected_paths}
    for check in checks:
        if not check.get('path'):
            continue
        path = _path_key(check['path'])
        if path in protected and observed_check(task, check) is False:
            conflicts.append({'rule':'PROTECTED_INPUT_BYTES', 'path':check['path']})
        for prior, original in previous:
            if prior['payload']['evaluation'] != 'MET_EXPECTATIONS':
                continue
            for old in prior['payload']['checks']:
                if ((not old.get('path') or _path_key(old['path']) == path)
                        and old['value'] == check['value']
                        and 'not_contains' in {old['kind'], check['kind']}
                        and old['kind'] != check['kind'] and observed_check(original, old) is True):
                    conflicts.append({'rule':'ESTABLISHED_FIXED_CHECK', 'feedbackId':prior['id'],
                                      'check':old})
    backed_check = None
    best_count = 0
    for check in checks:
        if observed_check(task, check) is not False:
            continue
        witnesses = {task['id']:feedback['id']}
        prompts = {task['prompt']}
        for prior, original in previous:
            if (prior['payload']['evaluation'] == 'NEEDS_IMPROVEMENT'
                    and original['prompt'] not in prompts
                    and check in prior['payload']['checks'] and observed_check(original, check) is False):
                witnesses.setdefault(original['id'], prior['id'])
                prompts.add(original['prompt'])
        if len(witnesses) > best_count:
            best_count = len(witnesses)
            evidence = list(witnesses.values())
            backed_check = check if best_count >= 2 else None
    if conflicts:
        category, reason = 'INVARIANT_CONFLICT', 'FIXED_CONSTRAINT_CONFLICT'
    elif current['scope'] != 'REUSABLE_PREFERENCE':
        category, reason = 'ONE_OFF_CONTEXT', 'FEEDBACK_TASK_ONLY'
    elif not checks:
        category, reason = 'STYLE_PREFERENCE', 'NO_FALSIFIABLE_DOCUMENT_REQUIREMENT'
    elif backed_check is None:
        category, reason = 'ONE_OFF_CONTEXT', 'CHECK_FAILURE_NOT_REPRODUCED'
    else:
        category, reason = 'SYSTEMIC_GAP', 'REPEATED_FIXED_CHECK_FAILURE'
    return {'category':category, 'reason':reason, 'corroborationCount':best_count,
            'evidenceIds':evidence, 'conflictingRules':conflicts,
            'check':backed_check if category == 'SYSTEMIC_GAP' else None,
            'basis':'REPLAYABLE_FEEDBACK_AND_EXACT_OUTPUT_BYTES'}


_WORKFLOW = re.compile(r'(?:workflow|process|procedure|工作流程|流程|操作步骤)\Z', re.IGNORECASE)
_HARD_RULE = re.compile(
    r'\b(?:must|never|required|gate|verify|protect|sha-256|unknown|receipt|do not)\b|必须|禁止|核验|保护|验证|回执',
    re.IGNORECASE)


def prune_workflow(instructions):
    """Remove only repeated top-level procedural list lines in a workflow section."""
    seen = set()
    kept = []
    workflow, fence = False, None
    for line in instructions.splitlines(keepends=True):
        body = line.rstrip()
        if marker := re.match(r'^ {0,3}(`{3,}|~{3,})(.*)$', body):
            char, width = marker[1][0], len(marker[1])
            if fence is None:
                fence = (char, width)
            elif fence[0] == char and width >= fence[1] and not marker[2].strip():
                fence = None
        if fence is None:
            if heading := re.fullmatch(r'#{1,6}[ \t]+(.+)', body):
                workflow = bool(_WORKFLOW.fullmatch(heading[1].strip()))
                seen.clear()
            if workflow and body.startswith(('- ', '* ')) and not _HARD_RULE.search(body):
                # Only adjacent duplicates without intervening paragraph content
                # can be removed safely without changing local scope or ordering.
                if body in seen:
                    continue
                seen = {body}
            else:
                seen.clear()
        else:
            seen.clear()
        kept.append(line)
    return ''.join(kept)


def token_count(text):
    """Deterministic local lexical count, independent of Provider billing."""
    return len(re.findall(r'[A-Za-z0-9_]+|[^\sA-Za-z0-9_]', text))
