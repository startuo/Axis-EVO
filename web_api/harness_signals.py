"""Read-only Phase 0 trajectory signal extraction for Axis-Evo Harness evolution.

Opens agent.sqlite3 strictly in read-only SQLite URI mode (never via AgentStore
write paths, never adding record kinds, never mutating database bytes).
"""
from __future__ import annotations

import argparse
from collections import Counter
from contextlib import contextmanager
from datetime import datetime, timedelta, timezone
import json
from pathlib import Path
import re
import sqlite3
import sys

from .memory.redaction import (
    MemoryFault,
    _ASSIGNMENT as _MEMORY_ASSIGNMENT,
    _PLACEHOLDER as _MEMORY_PLACEHOLDER,
    _SECRET as _MEMORY_SECRET,
    redact_for_export,
)

MIN_PHASE1_DAYS = 7
MIN_PHASE1_NEGATIVE_TURNS = 30
MAX_PROMPT_EXCERPT_CHARS = 200
MAX_TOP_ITEMS = 12

_PRIVATE_KEY_BLOCK_RE = re.compile(
    r'-----BEGIN [A-Z0-9 ]*PRIVATE KEY-----[\s\S]*?(?:-----END [A-Z0-9 ]*PRIVATE KEY-----|$)'
)
_EXTRA_SECRET_RE = re.compile(
    r'(?i)(?<![A-Za-z0-9_])Bearer[ \t]+[^\s"\'`,;]+'
    r'|(?<![A-Za-z0-9_])sk-[A-Za-z0-9._-]{4,}'
    r'|(?<![A-Za-z0-9_])(?:ghp|gho|ghu|ghs|ghr)_[A-Za-z0-9_]{4,}'
    r'|(?<![A-Za-z0-9_])github_pat_[A-Za-z0-9_]{4,}'
    r'|(?<![A-Za-z0-9_])AKIA[A-Z0-9]{12,}(?![A-Za-z0-9_])'
    r'|://[^\s/:@]+:[^\s/@]+@'
)
_FILE_URI_RE = re.compile(r'(?i)\bfile:///[^\s"\'`<>|)]+')
_WINDOWS_PATH_RE = re.compile(
    r'(?<![A-Za-z0-9_])[A-Za-z]:[\\/][^\s"\'`<>|),\uff08\uff09\uff0c\u3002\uff1b\uff1a\uff01\uff1f\u3011\u300b\]]+'
)
_UNC_PATH_RE = re.compile(
    r'\\\\[^\s\\/"\'`<>|]+\\[^\s"\'`<>|),\uff08\uff09\uff0c\u3002\uff1b\uff1a\uff01\uff1f\u3011\u300b\]]+'
)
_UNIX_PATH_RE = re.compile(
    r'(?<![A-Za-z0-9_])/(?:Users|home|etc|var|root)/[^\s"\'`<>|),\uff08\uff09\uff0c\u3002\uff1b\uff1a\uff01\uff1f\u3011\u300b\]]+'
)
_SINCE_RE = re.compile(r'^\s*(\d+)\s*([dh]?)\s*$', re.IGNORECASE)

_NEGATIVE_PREFIXES = (
    'explicit_negative',
    'user_cancelled',
    'terminal_non_ok',
    'tool_rejected:',
    'retried',
    'approval_denied',
)


def _utc_now() -> datetime:
    return datetime.now(timezone.utc)


def _iso_utc(dt: datetime) -> str:
    return dt.astimezone(timezone.utc).isoformat().replace('+00:00', 'Z')


def _parse_iso(value: object) -> datetime | None:
    if not isinstance(value, str) or not value:
        return None
    try:
        parsed = datetime.fromisoformat(value)
    except ValueError:
        return None
    if parsed.tzinfo is None:
        return parsed.replace(tzinfo=timezone.utc)
    return parsed.astimezone(timezone.utc)


def parse_since(spec: str | int | float) -> tuple[int | float, timedelta]:
    """Parse --since values like '7d', '24h', or integer days."""
    if isinstance(spec, bool):
        raise ValueError('Invalid --since value')
    if isinstance(spec, (int, float)):
        if spec <= 0:
            raise ValueError('since_days must be positive')
        return spec, timedelta(days=float(spec))
    if not isinstance(spec, str):
        raise ValueError('Invalid --since value')
    match = _SINCE_RE.fullmatch(spec)
    if not match:
        raise ValueError(f'Unsupported --since format: {spec!r}. Use e.g. 7d, 24h, or 7.')
    amount = int(match.group(1))
    unit = match.group(2).lower()
    if amount <= 0:
        raise ValueError('--since duration must be positive')
    if unit == 'h':
        days: int | float = amount // 24 if amount % 24 == 0 else round(amount / 24.0, 2)
        return days, timedelta(hours=amount)
    return amount, timedelta(days=amount)


def _scrub_assignment(match: re.Match[str]) -> str:
    value = match.group(1).split('#', 1)[0].strip().strip('"\'')
    if _MEMORY_PLACEHOLDER.fullmatch(value):
        return match.group(0)
    prefix = match.group(0)[:match.start(1) - match.start(0)]
    return f'{prefix}[REDACTED_SECRET]'


def redact_prompt_excerpt(text: object, *, max_chars: int = MAX_PROMPT_EXCERPT_CHARS) -> str:
    """Redact credentials and local paths via existing memory rules plus extra scrubbers."""
    if not isinstance(text, str) or not text.strip():
        return ''
    cleaned = _PRIVATE_KEY_BLOCK_RE.sub('[REDACTED_SECRET]', text)
    cleaned = _MEMORY_ASSIGNMENT.sub(_scrub_assignment, cleaned)
    cleaned = _MEMORY_SECRET.sub('[REDACTED_SECRET]', cleaned)
    cleaned = _EXTRA_SECRET_RE.sub('[REDACTED_SECRET]', cleaned)
    cleaned = _FILE_URI_RE.sub('[local path]', cleaned)
    cleaned = _WINDOWS_PATH_RE.sub('[local path]', cleaned)
    cleaned = _UNC_PATH_RE.sub('[local path]', cleaned)
    cleaned = _UNIX_PATH_RE.sub('[local path]', cleaned)
    try:
        cleaned = redact_for_export(cleaned)
    except MemoryFault:
        return '[REDACTED_SENSITIVE_PROMPT]'
    cleaned = re.sub(r'\s+', ' ', cleaned).strip()
    if len(cleaned) <= max_chars:
        return cleaned
    if max_chars <= 3:
        return cleaned[:max_chars]
    return cleaned[:max_chars - 3].rstrip() + '...'


def _empty_summary(since_days: int | float) -> dict:
    return {
        'sinceDays': since_days,
        'activeDays': 0,
        'totalTurns': 0,
        'negativeSignalTurns': 0,
        'positiveSignalTurns': 0,
        'phase1Gate': {
            'minDays': MIN_PHASE1_DAYS,
            'minNegativeTurns': MIN_PHASE1_NEGATIVE_TURNS,
            'daysMet': False,
            'negativeTurnsMet': False,
            'ready': False,
        },
        'topRejectionCodes': [],
        'topFailedTools': [],
        'modelBreakdown': [],
    }


@contextmanager
def _open_readonly_db(db_path: Path):
    """Open agent.sqlite3 strictly read-only without creating WAL/SHM sidecars when idle."""
    resolved = db_path.resolve()
    base_uri = resolved.as_uri()
    wal_active = (
        resolved.with_name(resolved.name + '-wal').exists()
        or resolved.with_name(resolved.name + '-shm').exists()
    )
    uris = (f'{base_uri}?mode=ro',) if wal_active else (f'{base_uri}?mode=ro&immutable=1', f'{base_uri}?mode=ro')
    conn = None
    last_error: sqlite3.Error | None = None
    for uri in uris:
        try:
            conn = sqlite3.connect(uri, uri=True, timeout=5.0)
            conn.row_factory = sqlite3.Row
            conn.execute('PRAGMA query_only = ON')
            # Touch sqlite_master to confirm readability on the chosen URI mode.
            conn.execute("SELECT 1 FROM sqlite_master LIMIT 1").fetchone()
            break
        except sqlite3.Error as error:
            last_error = error
            if conn is not None:
                conn.close()
                conn = None
    if conn is None:
        if last_error is not None:
            raise last_error
        raise sqlite3.OperationalError('Unable to open agent.sqlite3 in read-only mode')
    try:
        yield conn
    finally:
        conn.close()


def _safe_json_dict(raw: object) -> dict:
    if not isinstance(raw, str):
        return {}
    try:
        parsed = json.loads(raw)
    except (ValueError, TypeError):
        return {}
    return parsed if isinstance(parsed, dict) else {}


def _nonneg_int(value: object) -> int:
    return value if type(value) is int and value >= 0 else 0


def _extract_usage(payload: dict) -> tuple[int, int, int, int, bool]:
    usage = payload.get('usage')
    if not isinstance(usage, dict):
        return 0, 0, 0, 0, False
    if 'promptTokens' in usage or 'completionTokens' in usage or 'totalTokens' in usage:
        prompt = _nonneg_int(usage.get('promptTokens'))
        completion = _nonneg_int(usage.get('completionTokens'))
        total = _nonneg_int(usage.get('totalTokens')) or (prompt + completion)
        cache_hit = _nonneg_int(usage.get('cacheHitTokens'))
        return prompt, completion, total, cache_hit, True
    if 'prompt_tokens' in usage or 'completion_tokens' in usage or 'total_tokens' in usage:
        prompt = _nonneg_int(usage.get('prompt_tokens'))
        completion = _nonneg_int(usage.get('completion_tokens'))
        total = _nonneg_int(usage.get('total_tokens')) or (prompt + completion)
        details = usage.get('prompt_tokens_details') if isinstance(usage.get('prompt_tokens_details'), dict) else {}
        cache_hit = _nonneg_int(
            usage.get('cacheHitTokens', usage.get('prompt_cache_hit_tokens', details.get('cached_tokens')))
        )
        return prompt, completion, total, cache_hit, True
    if 'input_tokens' in usage or 'output_tokens' in usage:
        miss = _nonneg_int(usage.get('input_tokens'))
        cache_hit = _nonneg_int(usage.get('cache_read_input_tokens'))
        cache_write = _nonneg_int(usage.get('cache_creation_input_tokens'))
        prompt = miss + cache_hit + cache_write
        completion = _nonneg_int(usage.get('output_tokens'))
        return prompt, completion, prompt + completion, cache_hit, True
    return 0, 0, 0, 0, False


def _is_negative_signal(signal: str) -> bool:
    return any(signal == prefix or signal.startswith(prefix) for prefix in _NEGATIVE_PREFIXES)


def _dedupe_preserve(items: list[str]) -> list[str]:
    seen: set[str] = set()
    ordered: list[str] = []
    for item in items:
        if item not in seen:
            seen.add(item)
            ordered.append(item)
    return ordered


def _collect(data_dir: str | Path, *, since_days: int | float = 7,
             since_delta: timedelta | None = None, now: datetime | None = None) -> tuple[dict, list[dict]]:
    if isinstance(since_days, bool) or not isinstance(since_days, (int, float)) or since_days <= 0:
        raise ValueError('since_days must be a positive number')
    delta = since_delta if since_delta is not None else timedelta(days=float(since_days))
    ref_now = now.astimezone(timezone.utc) if now is not None else _utc_now()
    cutoff = ref_now - delta

    db_path = Path(data_dir) / 'agent.sqlite3'
    if not db_path.is_file() or db_path.stat().st_size == 0:
        return _empty_summary(since_days), []

    try:
        with _open_readonly_db(db_path) as conn:
            has_table = conn.execute(
                "SELECT 1 FROM sqlite_master WHERE type='table' AND name='agent_records'"
            ).fetchone()
            if has_table is None:
                return _empty_summary(since_days), []

            turn_rows = conn.execute(
                "SELECT seq, id, workspace_id, parent_id, payload_json, created_at "
                "FROM agent_records WHERE kind='turn' ORDER BY seq ASC"
            ).fetchall()
            if not turn_rows:
                return _empty_summary(since_days), []

            retried_turn_ids: set[str] = set()
            selected_turns: list[tuple[sqlite3.Row, dict, datetime]] = []
            for row in turn_rows:
                payload = _safe_json_dict(row['payload_json'])
                if payload.get('evaluation'):
                    continue
                continued_from = payload.get('continuedFrom')
                if isinstance(continued_from, str) and continued_from:
                    retried_turn_ids.add(continued_from)
                created_dt = _parse_iso(row['created_at'])
                if created_dt is None or created_dt < cutoff:
                    continue
                selected_turns.append((row, payload, created_dt))

            if not selected_turns:
                return _empty_summary(since_days), []

            turn_ids = [row['id'] for row, _, _ in selected_turns]
            children_by_turn: dict[str, list[sqlite3.Row]] = {tid: [] for tid in turn_ids}
            relevant_kinds = (
                'agent_feedback',
                'cancel',
                'terminal',
                'tool_intent',
                'tool_result',
                'assistant',
                'command_approval_decision',
                'model_usage',
            )
            kind_slots = ','.join('?' for _ in relevant_kinds)
            # Chunk IN queries so large histories never exceed SQLite's variable limit.
            for start in range(0, len(turn_ids), 400):
                batch = turn_ids[start:start + 400]
                id_slots = ','.join('?' for _ in batch)
                child_rows = conn.execute(
                    f'SELECT seq, id, kind, parent_id, payload_json, created_at '
                    f'FROM agent_records '
                    f'WHERE kind IN ({kind_slots}) AND parent_id IN ({id_slots}) '
                    f'ORDER BY seq ASC',
                    (*relevant_kinds, *batch),
                ).fetchall()
                for child in child_rows:
                    children_by_turn[child['parent_id']].append(child)
    except sqlite3.DatabaseError:
        return _empty_summary(since_days), []

    active_day_keys: set[str] = set()
    rejection_counts: Counter[str] = Counter()
    failed_tool_counts: Counter[str] = Counter()
    model_stats: dict[tuple[str, str, str], list[int]] = {}
    negative_turns = 0
    positive_turns = 0
    turn_entries: list[dict] = []

    for row, payload, created_dt in selected_turns:
        tid = row['id']
        active_day_keys.add(created_dt.strftime('%Y-%m-%d'))
        profile = payload.get('profile') if isinstance(payload.get('profile'), dict) else {}
        model_identity = {
            'profileId': str(profile.get('id') or ''),
            'modelId': str(profile.get('modelId') or ''),
            'protocol': str(profile.get('protocol') or ''),
            'configSha256': str(profile.get('configSha256') or ''),
        }

        children = children_by_turn.get(tid, [])
        intent_to_tool: dict[str, str] = {}
        call_to_tool: dict[str, str] = {}
        for child in children:
            ckind = child['kind']
            cpayload = _safe_json_dict(child['payload_json'])
            if ckind == 'tool_intent':
                tool_name = cpayload.get('tool')
                if isinstance(tool_name, str) and tool_name:
                    intent_to_tool[child['id']] = tool_name
                    cid = cpayload.get('callId')
                    if isinstance(cid, str) and cid:
                        call_to_tool[cid] = tool_name
            elif ckind == 'assistant':
                msg = cpayload.get('message') if isinstance(cpayload.get('message'), dict) else {}
                tool_calls = msg.get('tool_calls') if isinstance(msg.get('tool_calls'), list) else []
                for call in tool_calls:
                    if not isinstance(call, dict):
                        continue
                    cid = call.get('id')
                    fn = call.get('function') if isinstance(call.get('function'), dict) else {}
                    tname = fn.get('name')
                    if isinstance(cid, str) and cid and isinstance(tname, str) and tname:
                        call_to_tool.setdefault(cid, tname)

        tool_sequence: list[str] = []
        recorded_call_ids: set[str] = set()
        rejection_codes: list[str] = []
        raw_signals: list[str] = []
        terminal_status: str | None = None
        prompt_tokens = 0
        completion_tokens = 0
        total_tokens = 0
        cache_hit_tokens = 0
        usage_responses = 0
        duration_ms = 0.0

        for child in children:
            ckind = child['kind']
            cpayload = _safe_json_dict(child['payload_json'])
            if ckind == 'tool_intent':
                tool_name = cpayload.get('tool')
                if isinstance(tool_name, str) and tool_name:
                    tool_sequence.append(tool_name)
                cid = cpayload.get('callId')
                if isinstance(cid, str) and cid:
                    recorded_call_ids.add(cid)
            elif ckind == 'tool_result':
                cid = cpayload.get('callId')
                iid = cpayload.get('intentId')
                tool_name = (
                    (intent_to_tool.get(iid) if isinstance(iid, str) else None)
                    or (call_to_tool.get(cid) if isinstance(cid, str) else None)
                    or 'unknown_tool'
                )
                if isinstance(cid, str) and cid and cid not in recorded_call_ids:
                    tool_sequence.append(tool_name)
                    recorded_call_ids.add(cid)
                status = cpayload.get('status')
                data = cpayload.get('data') if isinstance(cpayload.get('data'), dict) else {}
                if status == 'REJECTED':
                    code = str(cpayload.get('code') or 'UNKNOWN_REJECTION')
                    rejection_codes.append(code)
                    rejection_counts[code] += 1
                    failed_tool_counts[tool_name] += 1
                    raw_signals.append(f'tool_rejected:{code}')
                elif status in ('FAILED', 'UNKNOWN'):
                    failed_tool_counts[tool_name] += 1
                elif status == 'SUCCESS':
                    exit_code = data.get('exitCode')
                    if (type(exit_code) is int and exit_code != 0) or data.get('validationStatus') == 'FAILED':
                        failed_tool_counts[tool_name] += 1
            elif ckind == 'agent_feedback':
                evaluation = cpayload.get('evaluation')
                if evaluation == 'NEEDS_IMPROVEMENT':
                    raw_signals.append('explicit_negative')
                elif evaluation == 'MET_EXPECTATIONS':
                    raw_signals.append('explicit_positive')
            elif ckind == 'cancel':
                raw_signals.append('user_cancelled')
            elif ckind == 'terminal':
                tstatus = cpayload.get('status')
                if isinstance(tstatus, str) and tstatus:
                    terminal_status = tstatus
            elif ckind == 'command_approval_decision':
                if cpayload.get('status') == 'denied':
                    raw_signals.append('approval_denied')
            elif ckind == 'model_usage':
                dur = cpayload.get('durationMs')
                if isinstance(dur, (int, float)) and not isinstance(dur, bool) and dur >= 0:
                    duration_ms += float(dur)
                p_tok, c_tok, t_tok, hit_tok, ok = _extract_usage(cpayload)
                if ok:
                    prompt_tokens += p_tok
                    completion_tokens += c_tok
                    total_tokens += t_tok
                    cache_hit_tokens += hit_tok
                    usage_responses += 1

        if terminal_status is not None and terminal_status != 'COMPLETED':
            raw_signals.append(f'terminal_non_ok:{terminal_status}')
        if tid in retried_turn_ids:
            raw_signals.append('retried')

        signals = _dedupe_preserve(raw_signals)
        has_negative = any(_is_negative_signal(sig) for sig in signals)
        has_positive = 'explicit_positive' in signals
        if has_negative:
            negative_turns += 1
        if has_positive:
            positive_turns += 1

        mkey = (model_identity['modelId'], model_identity['protocol'], model_identity['configSha256'])
        bucket = model_stats.setdefault(mkey, [0, 0])
        bucket[0] += 1
        if has_negative:
            bucket[1] += 1

        turn_entries.append({
            'turnId': tid,
            'workspaceId': row['workspace_id'],
            'createdAt': row['created_at'],
            'toolSequence': tool_sequence,
            'rejectionCodes': rejection_codes,
            'signals': signals,
            'terminalStatus': terminal_status,
            'tokenUsage': {
                'promptTokens': prompt_tokens,
                'completionTokens': completion_tokens,
                'totalTokens': total_tokens,
                'cacheHitTokens': cache_hit_tokens,
                'responses': usage_responses,
                'durationMs': round(duration_ms, 2),
            },
            'modelIdentity': model_identity,
            'promptExcerpt': redact_prompt_excerpt(payload.get('prompt', '')),
        })

    active_days = len(active_day_keys)
    days_met = active_days >= MIN_PHASE1_DAYS
    negative_turns_met = negative_turns >= MIN_PHASE1_NEGATIVE_TURNS

    top_rejections = [
        {'code': code, 'count': count}
        for code, count in sorted(rejection_counts.items(), key=lambda item: (-item[1], item[0]))[:MAX_TOP_ITEMS]
    ]
    top_failed_tools = [
        {'tool': tool, 'count': count}
        for tool, count in sorted(failed_tool_counts.items(), key=lambda item: (-item[1], item[0]))[:MAX_TOP_ITEMS]
    ]
    model_breakdown = [
        {
            'modelId': mkey[0],
            'protocol': mkey[1],
            'configSha256': mkey[2],
            'turns': counts[0],
            'negativeTurns': counts[1],
        }
        for mkey, counts in sorted(
            model_stats.items(),
            key=lambda item: (-item[1][0], -item[1][1], item[0][0], item[0][1], item[0][2]),
        )
    ]

    summary = {
        'sinceDays': since_days,
        'activeDays': active_days,
        'totalTurns': len(turn_entries),
        'negativeSignalTurns': negative_turns,
        'positiveSignalTurns': positive_turns,
        'phase1Gate': {
            'minDays': MIN_PHASE1_DAYS,
            'minNegativeTurns': MIN_PHASE1_NEGATIVE_TURNS,
            'daysMet': days_met,
            'negativeTurnsMet': negative_turns_met,
            'ready': days_met and negative_turns_met,
        },
        'topRejectionCodes': top_rejections,
        'topFailedTools': top_failed_tools,
        'modelBreakdown': model_breakdown,
    }
    return summary, turn_entries


def summarize_data_dir(data_dir: str | Path, *, since_days: int | float = 7,
                       now: datetime | None = None) -> dict:
    """Return read-only aggregate trajectory signal summary without prompts or paths."""
    summary, _ = _collect(data_dir, since_days=since_days, now=now)
    return summary


def build_digest(data_dir: str | Path, *, since_days: int | float = 7,
                 since_delta: timedelta | None = None, now: datetime | None = None) -> dict:
    """Return read-only summary plus redacted per-turn trajectory records."""
    ref_now = now.astimezone(timezone.utc) if now is not None else _utc_now()
    summary, turns = _collect(data_dir, since_days=since_days, since_delta=since_delta, now=ref_now)
    return {
        'schemaVersion': 1,
        'generatedAt': _iso_utc(ref_now),
        'summary': summary,
        'turns': turns,
    }


def _md_cell(value: object) -> str:
    return str(value).replace('\u00b7', ' - ').replace('|', '\\|').replace('\r', ' ').replace('\n', ' ')


def render_digest_markdown(digest: dict) -> str:
    """Render a redacted human-readable Markdown digest (free of middot U+00B7 and local paths)."""
    summary = digest.get('summary') or {}
    gate = summary.get('phase1Gate') or {}
    turns = digest.get('turns') or []
    lines = [
        '# Axis-Evo Harness Phase 0 Trajectory Digest',
        '',
        f"- Generated At: `{digest.get('generatedAt', '')}`",
        f"- Window (Days): `{summary.get('sinceDays', 0)}`",
        f"- Active Days: `{summary.get('activeDays', 0)}` / `{gate.get('minDays', MIN_PHASE1_DAYS)}`",
        f"- Total Turns: `{summary.get('totalTurns', 0)}`",
        f"- Negative Signal Turns: `{summary.get('negativeSignalTurns', 0)}` / `{gate.get('minNegativeTurns', MIN_PHASE1_NEGATIVE_TURNS)}`",
        f"- Positive Signal Turns: `{summary.get('positiveSignalTurns', 0)}`",
        f"- Phase 1 Gate Ready: `{'YES' if gate.get('ready') else 'NO'}`",
        '',
        '## Top Rejection Codes',
        '',
    ]
    rejections = summary.get('topRejectionCodes') or []
    if rejections:
        lines.extend(['| Code | Count |', '| --- | ---: |'])
        for item in rejections:
            lines.append(f"| `{_md_cell(item['code'])}` | {item['count']} |")
    else:
        lines.append('None recorded in window.')

    lines.extend(['', '## Top Failed Tools', ''])
    failed_tools = summary.get('topFailedTools') or []
    if failed_tools:
        lines.extend(['| Tool | Count |', '| --- | ---: |'])
        for item in failed_tools:
            lines.append(f"| `{_md_cell(item['tool'])}` | {item['count']} |")
    else:
        lines.append('None recorded in window.')

    lines.extend(['', '## Model Breakdown', ''])
    models = summary.get('modelBreakdown') or []
    if models:
        lines.extend(['| Model ID | Protocol | Config SHA-256 | Turns | Negative Turns |', '| --- | --- | --- | ---: | ---: |'])
        for item in models:
            sha_short = str(item.get('configSha256') or '')[:12]
            lines.append(
                f"| `{_md_cell(item.get('modelId', ''))}` | `{_md_cell(item.get('protocol', ''))}` "
                f"| `{_md_cell(sha_short)}` | {item.get('turns', 0)} | {item.get('negativeTurns', 0)} |"
            )
    else:
        lines.append('No model turns recorded in window.')

    lines.extend(['', '## Redacted Turns', ''])
    if turns:
        lines.extend([
            '| Turn ID | Created At | Terminal | Signals | Tools | Tokens | Prompt Excerpt |',
            '| --- | --- | --- | --- | --- | ---: | --- |',
        ])
        for item in turns:
            signals_text = ', '.join(item.get('signals') or []) or 'none'
            tools_text = ', '.join(item.get('toolSequence') or []) or 'none'
            tokens = (item.get('tokenUsage') or {}).get('totalTokens', 0)
            lines.append(
                f"| `{_md_cell(item.get('turnId', ''))}` "
                f"| `{_md_cell(item.get('createdAt', ''))}` "
                f"| `{_md_cell(item.get('terminalStatus') or 'INCOMPLETE')}` "
                f"| `{_md_cell(signals_text)}` "
                f"| `{_md_cell(tools_text)}` "
                f"| {tokens} "
                f"| {_md_cell(item.get('promptExcerpt', ''))} |"
            )
    else:
        lines.append('No turns recorded in window.')

    return '\n'.join(lines) + '\n'


def write_digest(data_dir: str | Path, out_dir: str | Path, *,
                 since: str | int | float = '7d', now: datetime | None = None) -> dict:
    """Build digest and write digest.json + digest.md into out_dir."""
    since_days, since_delta = parse_since(since)
    digest = build_digest(data_dir, since_days=since_days, since_delta=since_delta, now=now)
    target = Path(out_dir)
    target.mkdir(parents=True, exist_ok=True)
    (target / 'digest.json').write_text(
        json.dumps(digest, ensure_ascii=False, indent=2) + '\n',
        encoding='utf-8',
    )
    (target / 'digest.md').write_text(
        render_digest_markdown(digest),
        encoding='utf-8',
    )
    return digest


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        prog='python -m web_api.harness_signals',
        description='Read-only Phase 0 trajectory signal digest generator for Axis-Evo.',
    )
    subparsers = parser.add_subparsers(dest='command', required=True)
    digest_parser = subparsers.add_parser('digest', help='Export redacted digest.json and digest.md')
    digest_parser.add_argument('--data-dir', required=True, help='Directory containing agent.sqlite3')
    digest_parser.add_argument('--since', default='7d', help='Time window (e.g. 7d, 24h, or integer days)')
    digest_parser.add_argument('--out', required=True, help='Output directory for digest.json and digest.md')

    args = parser.parse_args(argv)
    if args.command == 'digest':
        try:
            digest = write_digest(args.data_dir, args.out, since=args.since)
        except ValueError as error:
            print(str(error), file=sys.stderr)
            return 2
        print(json.dumps(digest['summary'], ensure_ascii=False))
        return 0
    return 2


if __name__ == '__main__':
    raise SystemExit(main())
