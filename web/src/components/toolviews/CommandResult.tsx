import { useEffect, useMemo, useRef, useState } from 'react';
import { Check, ChevronDown, ChevronUp, Copy, ShieldAlert, Terminal } from 'lucide-react';
import { formatDuration } from '../../lib/format';
import type { ParsedCommandData } from './classifyTool';

const COLLAPSE_LINE_LIMIT = 40;

export interface CommandResultProps {
  data: ParsedCommandData;
}

function splitOutputLines(raw: string): string[] {
  if (!raw) return [];
  const trimmedTrailing = raw.endsWith('\r\n')
    ? raw.slice(0, -2)
    : raw.endsWith('\n')
      ? raw.slice(0, -1)
      : raw;
  return trimmedTrailing.split(/\r?\n/);
}

export function CommandResult({ data }: CommandResultProps) {
  const [expanded, setExpanded] = useState(false);
  const [copyState, setCopyState] = useState<'idle' | 'copied' | 'failed'>('idle');
  const resetTimerRef = useRef<number | null>(null);

  useEffect(() => {
    return () => {
      if (resetTimerRef.current !== null) {
        window.clearTimeout(resetTimerRef.current);
      }
    };
  }, []);

  const stdoutLines = useMemo(() => splitOutputLines(data.stdout), [data.stdout]);
  const stderrLines = useMemo(() => splitOutputLines(data.stderr), [data.stderr]);
  const totalLines = stdoutLines.length + stderrLines.length;
  const isCollapsible = totalLines > COLLAPSE_LINE_LIMIT;

  const { visibleStdout, visibleStderr, hiddenStderrCount } = useMemo(() => {
    if (!isCollapsible || expanded) {
      return {
        visibleStdout: stdoutLines,
        visibleStderr: stderrLines,
        hiddenStderrCount: 0,
      };
    }
    const nextStdout = stdoutLines.slice(0, COLLAPSE_LINE_LIMIT);
    const remaining = Math.max(0, COLLAPSE_LINE_LIMIT - nextStdout.length);
    const nextStderr = stderrLines.slice(0, remaining);
    return {
      visibleStdout: nextStdout,
      visibleStderr: nextStderr,
      hiddenStderrCount: stderrLines.length - nextStderr.length,
    };
  }, [expanded, isCollapsible, stderrLines, stdoutLines]);

  const copyPayload = useMemo(() => {
    if (data.stdout && data.stderr) {
      return `${data.stdout}\n[STDERR]\n${data.stderr}`;
    }
    return data.stdout || data.stderr || '';
  }, [data.stderr, data.stdout]);

  const handleCopy = async () => {
    try {
      if (!navigator.clipboard?.writeText) {
        setCopyState('failed');
      } else {
        await navigator.clipboard.writeText(copyPayload);
        setCopyState('copied');
      }
    } catch {
      setCopyState('failed');
    }
    if (resetTimerRef.current !== null) {
      window.clearTimeout(resetTimerRef.current);
    }
    resetTimerRef.current = window.setTimeout(() => {
      setCopyState('idle');
      resetTimerRef.current = null;
    }, 1800);
  };

  const modeLabel =
    data.mode === 'docker' ? 'Docker 容器' : data.mode === 'host' ? '本机受控' : null;
  const modeBadgeClass = data.mode === 'docker' ? 'tv-badge-info' : 'tv-badge-warn';

  let exitBadgeLabel = 'UNKNOWN';
  let exitBadgeClass = 'tv-badge-warn';
  if (data.outcomeState === 'running') {
    exitBadgeLabel = '运行中';
    exitBadgeClass = 'tv-badge-info';
  } else if (data.outcomeState === 'unknown') {
    exitBadgeLabel = 'UNKNOWN';
    exitBadgeClass = 'tv-badge-warn';
  } else if (data.exitCode === 0 || (data.exitCode === null && data.outcomeState === 'success')) {
    exitBadgeLabel = 'exit 0';
    exitBadgeClass = 'tv-badge-success';
  } else if (data.exitCode !== null) {
    exitBadgeLabel = `exit ${data.exitCode}`;
    exitBadgeClass = 'tv-badge-danger';
  }

  return (
    <div className="tv-card tv-cmd" data-testid="command-result">
      <div className="tv-cmd-bar">
        <div className="tv-cmd-summary">
          <Terminal size={13} className="tv-cmd-icon" aria-hidden />
          <code className="tv-cmd-argv" title={data.commandLine || 'run_command'}>
            {data.commandLine || 'run_command'}
          </code>
        </div>
        <div className="tv-badges tv-cmd-meta">
          {modeLabel && <span className={`tv-badge ${modeBadgeClass}`}>{modeLabel}</span>}
          <span className={`tv-badge tv-mono ${exitBadgeClass}`}>{exitBadgeLabel}</span>
          <span className="tv-badge tv-trust-badge">
            <ShieldAlert size={12} aria-hidden />
            <span>不可信命令输出</span>
          </span>
          {data.durationMs !== undefined && (
            <span className="tv-dur">{formatDuration(data.durationMs)}</span>
          )}
          <button
            type="button"
            className="tv-action-btn tv-copy-btn"
            onClick={() => void handleCopy()}
            disabled={!copyPayload}
            aria-label="复制输出"
          >
            {copyState === 'copied' ? (
              <>
                <Check size={12} aria-hidden />
                <span>已复制</span>
              </>
            ) : copyState === 'failed' ? (
              <span>复制失败</span>
            ) : (
              <>
                <Copy size={12} aria-hidden />
                <span>复制输出</span>
              </>
            )}
          </button>
        </div>
      </div>

      <div className="tv-cmd-body">
        {visibleStdout.length === 0 && visibleStderr.length === 0 ? (
          <div className="tv-empty tv-cmd-empty">命令已执行，无输出内容</div>
        ) : (
          <>
            {visibleStdout.length > 0 && (
              <pre className="tv-pre tv-cmd-pre">{visibleStdout.join('\n')}</pre>
            )}
            {visibleStderr.length > 0 && (
              <div className="tv-cmd-stderr-block">
                <div className="tv-cmd-stream-label">STDERR</div>
                <pre className="tv-pre tv-cmd-pre tv-cmd-stderr-pre">{visibleStderr.join('\n')}</pre>
              </div>
            )}
          </>
        )}
      </div>

      {(isCollapsible || data.outputTruncated || hiddenStderrCount > 0) && (
        <div className="tv-cmd-foot">
          {isCollapsible && (
            <button
              type="button"
              className="tv-action-btn"
              aria-expanded={expanded}
              onClick={() => setExpanded((prev) => !prev)}
            >
              {expanded ? <ChevronUp size={13} aria-hidden /> : <ChevronDown size={13} aria-hidden />}
              <span>{expanded ? '收起输出' : `展开全部 ${totalLines} 行`}</span>
            </button>
          )}
          {hiddenStderrCount > 0 && !expanded && visibleStderr.length === 0 && (
            <span className="tv-trunc-note">另含 {hiddenStderrCount} 行 STDERR 输出</span>
          )}
          {data.outputTruncated && (
            <span className="tv-trunc-note">输出超出上限，已截断</span>
          )}
        </div>
      )}
    </div>
  );
}
