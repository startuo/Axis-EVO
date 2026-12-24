import { useState } from 'react';
import { ChevronDown, ChevronUp, ExternalLink, Globe, ShieldAlert } from 'lucide-react';
import { extractHostBadge, isSafeHttpsUrl, type ParsedWebFetchData } from './classifyTool';

export interface WebFetchResultProps {
  data: ParsedWebFetchData;
}

export function WebFetchResult({ data }: WebFetchResultProps) {
  const [expanded, setExpanded] = useState(false);

  const safeUrl = isSafeHttpsUrl(data.safeUrl ?? data.finalUrl) ?? isSafeHttpsUrl(data.url);
  const hostBadge = safeUrl ? extractHostBadge(safeUrl) : data.hostBadge;
  const displayTitle = data.title || hostBadge || data.finalUrl || data.url || '网页正文';
  const fallbackUrlText = data.finalUrl || data.url;

  return (
    <div className="tv-card tv-fetch" data-testid="web-fetch-result">
      <div className="tv-head">
        <div className="tv-head-main">
          <Globe size={14} className="tv-icon" aria-hidden />
          <span className="tv-title" title={displayTitle}>
            {displayTitle}
          </span>
        </div>
        <div className="tv-badges">
          {hostBadge && <span className="tv-host-badge">{hostBadge}</span>}
          <span className="tv-badge tv-badge-muted tv-mono">{data.totalChars.toLocaleString('en-US')} 字符</span>
          {data.truncated && <span className="tv-badge tv-badge-warn">已截断</span>}
          <span className="tv-badge tv-trust-badge">
            <ShieldAlert size={12} aria-hidden />
            <span>外部不可信材料</span>
          </span>
        </div>
      </div>

      <div className="tv-fetch-sub">
        <div className="tv-fetch-url-wrap">
          {safeUrl ? (
            <a
              className="tv-url-link"
              href={safeUrl}
              target="_blank"
              rel="noopener noreferrer"
              title={safeUrl}
            >
              <span className="tv-url-text">{safeUrl}</span>
              <ExternalLink size={12} className="tv-ext-icon" aria-hidden />
            </a>
          ) : fallbackUrlText ? (
            <span className="tv-url-plain" title={fallbackUrlText}>
              {fallbackUrlText}
            </span>
          ) : (
            <span className="tv-url-plain">未提供有效 HTTPS 地址</span>
          )}
        </div>
        <button
          type="button"
          className="tv-action-btn"
          aria-expanded={expanded}
          onClick={() => setExpanded((prev) => !prev)}
        >
          {expanded ? <ChevronUp size={13} aria-hidden /> : <ChevronDown size={13} aria-hidden />}
          <span>{expanded ? '收起正文' : '展开正文'}</span>
        </button>
      </div>

      {expanded && (
        <div className="tv-fetch-body">
          {data.content ? (
            <pre className="tv-pre tv-fetch-pre">{data.content}</pre>
          ) : (
            <div className="tv-empty">网页正文为空</div>
          )}
        </div>
      )}
    </div>
  );
}
