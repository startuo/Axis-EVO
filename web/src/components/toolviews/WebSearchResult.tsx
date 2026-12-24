import { ExternalLink, Globe, ShieldAlert } from 'lucide-react';
import { extractHostBadge, isSafeHttpsUrl, type ParsedWebSearchData } from './classifyTool';

export interface WebSearchResultProps {
  data: ParsedWebSearchData;
}

function formatEngineLabel(engine: string): string {
  const lower = engine.trim().toLowerCase();
  if (lower === 'duckduckgo') return 'DuckDuckGo';
  if (lower === 'bing') return 'Bing';
  return engine.trim();
}

export function WebSearchResult({ data }: WebSearchResultProps) {
  const engineLabel = formatEngineLabel(data.engine);

  return (
    <div className="tv-card tv-search" data-testid="web-search-result">
      <div className="tv-head">
        <div className="tv-head-main">
          <Globe size={14} className="tv-icon" aria-hidden />
          <span className="tv-title" title={data.query || '联网检索'}>
            {data.query || '联网检索'}
          </span>
        </div>
        <div className="tv-badges">
          {engineLabel && <span className="tv-badge tv-badge-info">{engineLabel}</span>}
          <span className="tv-badge tv-badge-muted">{data.resultCount} 条结果</span>
          {data.filteredByAllowedDomains && (
            <span className="tv-badge tv-badge-muted">已按白名单过滤</span>
          )}
          <span className="tv-badge tv-trust-badge">
            <ShieldAlert size={12} aria-hidden />
            <span>外部不可信材料</span>
          </span>
        </div>
      </div>

      {data.results.length === 0 ? (
        <div className="tv-empty">
          {data.filteredByAllowedDomains
            ? '未检索到符合工作区白名单域名的公开结果'
            : '未检索到匹配的公开网页结果'}
        </div>
      ) : (
        <ol className="tv-search-list">
          {data.results.map((entry, index) => {
            const safeUrl = isSafeHttpsUrl(entry.safeUrl ?? entry.url);
            const hostBadge = safeUrl ? extractHostBadge(safeUrl) : entry.hostBadge;
            return (
              <li key={`${entry.url || entry.title}-${index}`} className="tv-search-item">
                <div className="tv-search-item-head">
                  {safeUrl ? (
                    <a
                      className="tv-search-link"
                      href={safeUrl}
                      target="_blank"
                      rel="noopener noreferrer"
                    >
                      <span className="tv-search-title-text">{entry.title}</span>
                      <ExternalLink size={12} className="tv-ext-icon" aria-hidden />
                    </a>
                  ) : (
                    <span className="tv-search-title-plain">{entry.title}</span>
                  )}
                  {hostBadge && <span className="tv-host-badge">{hostBadge}</span>}
                </div>
                {entry.snippet && <p className="tv-search-snippet">{entry.snippet}</p>}
              </li>
            );
          })}
        </ol>
      )}
    </div>
  );
}
