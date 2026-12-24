import {
  Bot,
  FileDiff,
  FilePenLine,
  FileText,
  FolderOpen,
  Globe,
  Search,
  Sparkles,
  Terminal,
  Wrench,
  type LucideIcon,
} from 'lucide-react';
import type { Item } from '@axis/protocol';
import { toolArgSummary, truncate } from '../../lib/format';
import { extractToolTargetPath } from '../../lib/transcript';

export type ToolCategory = 'read' | 'edit' | 'shell' | 'search' | 'web' | 'other';

export interface ToolActionDescriptor {
  verb: string;
  target: string;
  icon: LucideIcon;
  category: ToolCategory;
}

export interface WebSearchResultItem {
  title: string;
  url: string;
  safeUrl: string | null;
  hostBadge: string;
  snippet: string;
}

export interface ParsedWebSearchData {
  query: string;
  engine: string;
  results: WebSearchResultItem[];
  resultCount: number;
  filteredByAllowedDomains: boolean;
  trust: string;
}

export interface ParsedWebFetchData {
  url: string;
  finalUrl: string;
  safeUrl: string | null;
  hostBadge: string;
  statusCode?: number;
  contentType: string;
  title: string;
  content: string;
  totalChars: number;
  truncated: boolean;
  contentSha256: string;
  trust: string;
}

export type CommandMode = 'docker' | 'host' | 'unknown';
export type CommandOutcomeState = 'success' | 'failed' | 'unknown' | 'running';

export interface ParsedCommandData {
  commandLine: string;
  argv: string[];
  mode: CommandMode;
  engine: string;
  status: string;
  outcomeState: CommandOutcomeState;
  exitCode: number | null;
  stdout: string;
  stderr: string;
  outputTruncated: boolean;
  durationMs?: number;
  trust: string;
}

type UnknownRecord = Record<string, unknown>;

function asRecord(value: unknown): UnknownRecord | null {
  if (value !== null && typeof value === 'object' && !Array.isArray(value)) {
    return value as UnknownRecord;
  }
  return null;
}

function asString(value: unknown): string {
  return typeof value === 'string' ? value : '';
}

function asFiniteNumber(value: unknown): number | undefined {
  return typeof value === 'number' && Number.isFinite(value) ? value : undefined;
}

function extractStringArray(value: unknown): string[] {
  if (!Array.isArray(value)) return [];
  return value.filter((entry): entry is string => typeof entry === 'string');
}

function formatArgvLine(argv: string[]): string {
  return argv
    .map((arg) => {
      if (arg.length === 0) return '""';
      if (/[\s"'\\]/.test(arg)) return JSON.stringify(arg);
      return arg;
    })
    .join(' ');
}

function formatShellTarget(args: Record<string, unknown> | undefined): string {
  const summary = toolArgSummary(args);
  if (summary) return summary;
  const argv = extractStringArray(args?.argv);
  if (argv.length > 0) return truncate(formatArgvLine(argv), 80);
  return '';
}

/**
 * Classifies a tool call into verb, target, icon, and category.
 * Web and browser tools are matched before generic `search` substrings so
 * `web_search` is never misclassified as workspace search.
 */
export function describeToolAction(call: Item): ToolActionDescriptor {
  const name = (call.tool ?? '').toLowerCase();
  const path = extractToolTargetPath(call);

  if (name === 'web_search') {
    return { verb: '联网检索', target: toolArgSummary(call.args), icon: Globe, category: 'web' };
  }
  if (name === 'web_fetch') {
    return { verb: '抓取网页', target: toolArgSummary(call.args), icon: Globe, category: 'web' };
  }
  if (name === 'browser_read' || name === 'browser_snapshot' || call.toolKind === 'browser') {
    return { verb: '观察页面', target: toolArgSummary(call.args), icon: Globe, category: 'web' };
  }
  if (call.toolKind === 'web') {
    return { verb: '访问', target: toolArgSummary(call.args), icon: Globe, category: 'web' };
  }

  if (
    name === 'read_document' ||
    name === 'read_file' ||
    name === 'fs.read' ||
    name === 'view_file' ||
    name === 'cat'
  ) {
    return { verb: '读取', target: path ?? toolArgSummary(call.args), icon: FileText, category: 'read' };
  }
  if (name === 'write_document' || name === 'write_file' || name === 'fs.write' || name === 'create_file') {
    return { verb: '写入', target: path ?? toolArgSummary(call.args), icon: FilePenLine, category: 'edit' };
  }
  if (
    name === 'apply_patch' ||
    name === 'edit_file' ||
    name === 'patch' ||
    name === 'patch_file' ||
    name === 'patch_lines' ||
    call.toolKind === 'patch'
  ) {
    return { verb: '编辑', target: path ?? toolArgSummary(call.args), icon: FileDiff, category: 'edit' };
  }
  if (name === 'list_files' || name === 'fs.list' || name === 'list_dir') {
    return { verb: '浏览', target: path ?? '.', icon: FolderOpen, category: 'read' };
  }
  if (name.includes('search') || name.includes('grep') || name === 'glob' || call.toolKind === 'search') {
    return { verb: '检索', target: toolArgSummary(call.args) || path || '', icon: Search, category: 'search' };
  }
  if (
    name === 'shell' ||
    name === 'bash' ||
    name === 'exec' ||
    name === 'run_command' ||
    name === 'run_checks' ||
    call.toolKind === 'shell'
  ) {
    return { verb: '运行', target: formatShellTarget(call.args), icon: Terminal, category: 'shell' };
  }
  if (name.includes('agent') || call.toolKind === 'subagent') {
    const label = typeof call.args?.name === 'string' ? call.args.name : toolArgSummary(call.args);
    return { verb: '子代理', target: label, icon: Bot, category: 'other' };
  }
  if (call.toolKind === 'skill') {
    return { verb: '技能', target: toolArgSummary(call.args), icon: Sparkles, category: 'other' };
  }
  return { verb: call.tool ?? '工具', target: path ?? toolArgSummary(call.args), icon: Wrench, category: 'other' };
}

/**
 * Strictly validates that a URL uses the `https:` scheme.
 * Rejects `http:`, `javascript:`, `data:`, control characters, credentials, and malformed inputs.
 */
export function isSafeHttpsUrl(raw: unknown): string | null {
  if (typeof raw !== 'string') return null;
  const trimmed = raw.trim();
  if (!trimmed || /[\u0000-\u001f\u007f]/.test(trimmed)) return null;
  try {
    const parsed = new URL(trimmed);
    if (parsed.protocol !== 'https:') return null;
    if (!parsed.hostname) return null;
    if (parsed.username || parsed.password) return null;
    return parsed.href;
  } catch {
    return null;
  }
}

/** Extracts the hostname from a URL without a leading `www.` prefix. */
export function extractHostBadge(httpsUrl: string): string {
  try {
    const parsed = new URL(httpsUrl);
    return parsed.hostname.replace(/^www\./i, '');
  } catch {
    return '';
  }
}

/** Tolerant parser for `web_search` tool result payloads. */
export function parseWebSearchData(data: unknown): ParsedWebSearchData | null {
  const obj = asRecord(data);
  if (!obj) return null;
  if (!Array.isArray(obj.results)) return null;

  const results: WebSearchResultItem[] = [];
  for (const entry of obj.results) {
    const row = asRecord(entry);
    if (!row) continue;
    const rawUrl = asString(row.url).trim();
    const safeUrl = isSafeHttpsUrl(rawUrl);
    const domainFallback = asString(row.domain).trim().replace(/^www\./i, '');
    const hostBadge = safeUrl ? extractHostBadge(safeUrl) : domainFallback;
    const rawTitle = asString(row.title).trim();
    const title = rawTitle || hostBadge || rawUrl || '未命名来源';
    const snippet = asString(row.snippet).trim();
    results.push({ title, url: rawUrl, safeUrl, hostBadge, snippet });
  }

  const query = asString(obj.query).trim();
  const engine = asString(obj.engine).trim();
  const count = asFiniteNumber(obj.resultCount);
  const resultCount = count !== undefined && count >= 0 ? Math.floor(count) : results.length;
  const filteredByAllowedDomains = obj.filteredByAllowedDomains === true;
  const trust = asString(obj.trust).trim() || 'UNTRUSTED_WEB_CONTENT';

  return {
    query,
    engine,
    results,
    resultCount,
    filteredByAllowedDomains,
    trust,
  };
}

/** Tolerant parser for `web_fetch` tool result payloads. */
export function parseWebFetchData(data: unknown): ParsedWebFetchData | null {
  const obj = asRecord(data);
  if (!obj) return null;

  const hasContent = typeof obj.content === 'string';
  const hasFinalUrl = typeof obj.finalUrl === 'string' && obj.finalUrl.trim().length > 0;
  const hasStatusCode = asFiniteNumber(obj.statusCode) !== undefined;
  if (!hasContent && !hasFinalUrl && !hasStatusCode) return null;

  const url = asString(obj.url).trim();
  const finalUrl = asString(obj.finalUrl).trim() || url;
  const safeUrl = isSafeHttpsUrl(finalUrl) ?? isSafeHttpsUrl(url);
  const hostBadge = safeUrl ? extractHostBadge(safeUrl) : '';
  const content = asString(obj.content);
  const totalCharsRaw = asFiniteNumber(obj.totalChars);
  const totalChars = totalCharsRaw !== undefined && totalCharsRaw >= 0 ? Math.floor(totalCharsRaw) : content.length;

  return {
    url,
    finalUrl,
    safeUrl,
    hostBadge,
    statusCode: asFiniteNumber(obj.statusCode),
    contentType: asString(obj.contentType).trim(),
    title: asString(obj.title).trim(),
    content,
    totalChars,
    truncated: obj.truncated === true,
    contentSha256: asString(obj.contentSha256).trim(),
    trust: asString(obj.trust).trim() || 'UNTRUSTED_WEB_CONTENT',
  };
}

const KNOWN_EXEC_STATUSES = new Set(['SUCCESS', 'FAILED', 'TIMED_OUT', 'CANCELLED', 'UNKNOWN']);

/** Tolerant parser for `run_command` tool call and result items. */
export function parseCommandData(call: Item, result?: Item): ParsedCommandData | null {
  const data = asRecord(result?.data) ?? asRecord(call.data);
  const rawStatus = asString(data?.status).trim().toUpperCase();
  const itemStatus = result?.status ?? call.status;

  const exitCode =
    asFiniteNumber(data?.exitCode) ??
    asFiniteNumber(result?.exitCode) ??
    asFiniteNumber(call.exitCode) ??
    null;

  const hasStdout =
    typeof data?.stdout === 'string' ||
    typeof result?.output === 'string' ||
    typeof call.output === 'string';
  const hasStderr = typeof data?.stderr === 'string';
  const hasModeOrEngine =
    typeof data?.mode === 'string' ||
    typeof data?.engine === 'string' ||
    typeof data?.containerId === 'string';
  const hasExecStatus = KNOWN_EXEC_STATUSES.has(rawStatus);
  const isUnknownItem = itemStatus === 'unknown';

  if (
    (call.status === 'rejected' || result?.status === 'rejected') &&
    !hasStdout &&
    !hasStderr &&
    exitCode === null
  ) {
    return null;
  }

  if (!hasStdout && !hasStderr && exitCode === null && !hasExecStatus && !isUnknownItem && !hasModeOrEngine) {
    return null;
  }

  const dataArgv = extractStringArray(data?.argv);
  const argsArgv = extractStringArray(call.args?.argv);
  const argv = dataArgv.length > 0 ? dataArgv : argsArgv;
  const commandLine =
    argv.length > 0
      ? formatArgvLine(argv)
      : (asString(call.args?.command).trim() || toolArgSummary(call.args));

  const engine = asString(data?.engine).trim();
  const rawMode = asString(data?.mode).trim().toLowerCase();
  let mode: CommandMode = 'unknown';
  if (rawMode === 'host' || engine.toUpperCase() === 'HOST_CONTROLLED') {
    mode = 'host';
  } else if (
    rawMode === 'docker' ||
    typeof data?.containerId === 'string' ||
    engine.toUpperCase().includes('DOCKER')
  ) {
    mode = 'docker';
  }

  let outcomeState: CommandOutcomeState;
  if (rawStatus === '' && (itemStatus === 'running' || itemStatus === 'pending') && exitCode === null) {
    outcomeState = 'running';
  } else if (
    rawStatus === 'UNKNOWN' ||
    isUnknownItem ||
    rawStatus === 'TIMED_OUT' ||
    rawStatus === 'CANCELLED' ||
    (exitCode === null && rawStatus !== 'SUCCESS' && itemStatus !== 'success')
  ) {
    outcomeState = 'unknown';
  } else if (exitCode === 0 || (exitCode === null && (rawStatus === 'SUCCESS' || itemStatus === 'success'))) {
    outcomeState = 'success';
  } else {
    outcomeState = 'failed';
  }

  const stdout =
    typeof data?.stdout === 'string'
      ? data.stdout
      : typeof result?.output === 'string'
        ? result.output
        : typeof call.output === 'string'
          ? call.output
          : '';
  const stderr = typeof data?.stderr === 'string' ? data.stderr : '';
  const outputTruncated =
    data?.outputTruncated === true ||
    result?.outputTruncated === true ||
    call.outputTruncated === true;
  const durationMs =
    asFiniteNumber(data?.durationMs) ??
    asFiniteNumber(result?.durationMs) ??
    asFiniteNumber(call.durationMs);
  const trust = asString(data?.trust).trim() || 'UNTRUSTED_COMMAND_OUTPUT';

  return {
    commandLine,
    argv,
    mode,
    engine,
    status: rawStatus || (itemStatus ? itemStatus.toUpperCase() : ''),
    outcomeState,
    exitCode,
    stdout,
    stderr,
    outputTruncated,
    durationMs,
    trust,
  };
}
