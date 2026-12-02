import { lazy, Suspense, useMemo, useState, type FormEvent } from 'react';
import {
  AlertTriangle, BookOpen, Check, ChevronRight, Plus, RefreshCw, Search, SlidersHorizontal, Trash2, X,
} from 'lucide-react';
import type { Session, Workspace } from '@axis/protocol';
import { CATEGORY_NAMES, type Category, type MemoryFlag, type MemoryItem, type Scope } from './types';
import { useMemoryData } from './useMemoryData';
import './memory.css';

const ConstellationGraph = lazy(() => import('../../components/ConstellationGraph'));

const CATEGORY_CHOICES = Object.entries(CATEGORY_NAMES).map(([value, label]) => (
  <option key={value} value={value}>{label}</option>
));

const FLAG_LABELS: Array<[MemoryFlag, string, string]> = [
  ['allowL0Injection', 'L0 注入', '每轮会话开始时自动载入只读快照'],
  ['allowToolRetrieval', '工具检索', '允许助手按需检索此条记忆'],
  ['allowVaultExport', 'Vault 导出', '允许纳入外部笔记导出范围'],
];

const SCOPE_OPTIONS: Array<{ value: Scope | 'all'; label: string }> = [
  { value: 'all', label: '全部' },
  { value: 'workspace', label: '工作区' },
  { value: 'global', label: '全局' },
];

type MemoryTab = 'active' | 'pending';

export default function MemoryView({ workspaces, sessions, currentSession, preferredWorkspace, initialGraph, onWorkspaceChange }: {
  workspaces: Workspace[]; sessions: Session[]; currentSession: Session | null;
  preferredWorkspace?: string | null; initialGraph?: boolean; onWorkspaceChange?: (id: string) => void;
}) {
  const [workspaceChoice, setWorkspaceChoice] = useState(preferredWorkspace ?? currentSession?.workspaceId ?? '');
  const [graph, setGraph] = useState(Boolean(initialGraph));
  const [sessionChoice, setSessionChoice] = useState(currentSession?.id ?? '');
  const [tab, setTab] = useState<MemoryTab>('active');
  const [scope, setScope] = useState<Scope | 'all'>('all');
  const [category, setCategory] = useState<Category | ''>('');
  const [query, setQuery] = useState('');
  const [addOpen, setAddOpen] = useState(false);
  const [advancedAddOpen, setAdvancedAddOpen] = useState(false);
  const [policyOpenId, setPolicyOpenId] = useState('');
  const [forgetting, setForgetting] = useState('');

  const workspace = workspaces.find(item => item.id === workspaceChoice) ?? workspaces[0];
  const workspaceId = workspace?.id ?? '';
  const threads = sessions.filter(item => item.workspaceId === workspaceId);
  const sessionId = threads.find(item => item.id === sessionChoice)?.id ?? threads[0]?.id ?? '';
  const data = useMemoryData(workspaceId, sessionId, scope, category);
  const { list, snapshot, busy, failure, mutate } = data;

  const filteredItems = useMemo(() => {
    const items = list?.items ?? [];
    const q = query.trim().toLowerCase();
    if (!q) return items;
    return items.filter(item =>
      item.title.toLowerCase().includes(q)
      || item.summary.toLowerCase().includes(q)
      || item.content.toLowerCase().includes(q),
    );
  }, [list?.items, query]);

  function changeItem(item: MemoryItem, action: string, changes?: Record<string, unknown>) {
    return mutate(`memory.${action}`, { memoryId: item.id, changes });
  }

  async function addMemory(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    const fields = new FormData(event.currentTarget);
    const content = String(fields.get('content') ?? '').trim();
    if (!content) return;
    const item: Record<string, FormDataEntryValue> = Object.fromEntries(fields);
    item.content = content;
    if (typeof item.title === 'string') {
      const trimmedTitle = item.title.trim();
      if (trimmedTitle) item.title = trimmedTitle;
      else delete item.title;
    }
    if (typeof item.conflictKey === 'string') {
      const trimmedKey = item.conflictKey.trim();
      if (trimmedKey) item.conflictKey = trimmedKey;
      else delete item.conflictKey;
    }
    if (await mutate('memory.add', { item })) {
      setAddOpen(false);
      setAdvancedAddOpen(false);
      setTab('active');
    }
  }

  const memoryEnabled = workspace ? workspace.memoryMode !== 'disabled' : false;
  const confirmedCount = list?.metrics.confirmedCount ?? 0;
  const pendingCount = list?.pending.length ?? 0;
  const tokenRatio = snapshot && snapshot.budgetTokens > 0
    ? Math.min(100, Math.round((snapshot.tokenCount / snapshot.budgetTokens) * 100))
    : 0;

  return (
    <div className="memory-view" data-view="memory">
      <div className="mem-shell">
        <header className="mem-header">
          <div className="mem-title-block">
            <h1 className="mem-title">记忆</h1>
            <p className="mem-subtitle">
              {!workspace
                ? '授权工作区后即可管理跨会话记忆'
                : !memoryEnabled
                  ? '当前工作区已关闭会话记忆注入'
                  : list
                    ? `${confirmedCount} 条生效${snapshot ? `，本会话已载入 ${snapshot.tokenCount} / ${snapshot.budgetTokens} Token` : ''}`
                    : '正在读取记忆…'}
            </p>
          </div>

          {workspace && (
            <div className="mem-header-actions">
              {workspaces.length > 1 && (
                <select
                  className="mem-select"
                  aria-label="选择工作区"
                  value={workspaceId}
                  onChange={event => {
                    setWorkspaceChoice(event.target.value);
                    onWorkspaceChange?.(event.target.value);
                    setSessionChoice('');
                    setForgetting('');
                    setPolicyOpenId('');
                    setAddOpen(false);
                    setAdvancedAddOpen(false);
                  }}
                >
                  {workspaces.map(item => <option key={item.id} value={item.id}>{item.name}</option>)}
                </select>
              )}
              <button type="button" className="button" aria-pressed={graph} onClick={() => setGraph(value => !value)}>
                {graph ? '列表视图' : '星光图谱'}
              </button>

              <label className="mem-switch" title="控制新回合是否载入并检索本工作区记忆">
                <input
                  type="checkbox"
                  aria-label="启用会话记忆"
                  checked={memoryEnabled}
                  disabled={busy}
                  onChange={event => void mutate('workspace.setMemoryMode', {
                    mode: event.target.checked ? 'enabled' : 'disabled',
                  })}
                />
                <span className="mem-switch-track" aria-hidden />
                <span>会话记忆</span>
              </label>

              <button
                type="button"
                className="button primary mem-add-btn"
                aria-expanded={addOpen}
                onClick={() => setAddOpen(open => !open)}
              >
                <Plus size={14} aria-hidden />
                <span>新增记忆</span>
              </button>

              <button type="button" className="icon-button" aria-label="刷新记忆" title="刷新" onClick={data.refresh}>
                <RefreshCw size={15} aria-hidden />
              </button>
            </div>
          )}
        </header>

        {failure && <div className="mem-error" role="alert">{failure}</div>}

        {!workspace ? (
          <div className="mem-empty">
            <BookOpen size={24} strokeWidth={1.5} aria-hidden />
            <p className="mem-empty-title">尚未授权工作区</p>
            <p className="mem-empty-desc">在设置中授权一个工作区后，可在此管理长期偏好、项目约束与避坑经验。</p>
          </div>
        ) : graph ? (
          <Suspense fallback={<p role="status">正在打开星光图谱…</p>}>
            <ConstellationGraph key={workspaceId} workspaceId={workspaceId} conversationId={sessionId} />
          </Suspense>
        ) : !list ? (
          <div className="mem-loading" role="status">正在读取记忆…</div>
        ) : (
          <>
            {addOpen && (
              <form className="mem-composer" onSubmit={addMemory} aria-label="新增记忆">
                <div className="mem-composer-head">
                  <strong>记录一条新记忆</strong>
                  <button
                    type="button"
                    className="icon-button"
                    aria-label="关闭新增表单"
                    onClick={() => { setAddOpen(false); setAdvancedAddOpen(false); }}
                  >
                    <X size={14} aria-hidden />
                  </button>
                </div>
                <textarea
                  className="mem-textarea"
                  name="content"
                  required
                  maxLength={4096}
                  rows={3}
                  autoFocus
                  aria-label="记忆内容"
                  placeholder="例如：交付前务必先核对固定输入回执，避免直接覆盖旧版本。"
                />
                <div className="mem-composer-bar">
                  <div className="mem-composer-fields">
                    <label className="mem-inline-field">
                      <span>作用域</span>
                      <select className="mem-select" name="scope" defaultValue="workspace">
                        <option value="workspace">当前工作区</option>
                        <option value="global">全局通用</option>
                      </select>
                    </label>
                    <label className="mem-inline-field">
                      <span>类别</span>
                      <select className="mem-select" name="category" defaultValue="fact">{CATEGORY_CHOICES}</select>
                    </label>
                    <button
                      type="button"
                      className="text-button mem-more-toggle"
                      aria-expanded={advancedAddOpen}
                      onClick={() => setAdvancedAddOpen(v => !v)}
                    >
                      {advancedAddOpen ? '收起高级项' : '标题与主题键'}
                    </button>
                  </div>
                  <div className="mem-composer-submit">
                    <button type="button" className="button" onClick={() => { setAddOpen(false); setAdvancedAddOpen(false); }}>取消</button>
                    <button className="button primary" type="submit" disabled={busy}>保存记忆</button>
                  </div>
                </div>
                {advancedAddOpen && (
                  <div className="mem-composer-extra">
                    <label className="mem-extra-field">
                      <span>标题（可选，默认自动提取）</span>
                      <input className="mem-input" name="title" maxLength={120} placeholder="简短标题" />
                    </label>
                    <label className="mem-extra-field">
                      <span>主题键（可选，用于识别冲突）</span>
                      <input className="mem-input" name="conflictKey" maxLength={120} placeholder="例如 delivery-receipt" />
                    </label>
                  </div>
                )}
              </form>
            )}

            <div className="mem-tabs" role="tablist" aria-label="记忆分类">
              <button
                type="button"
                role="tab"
                id="mem-tab-active"
                aria-controls="mem-panel-active"
                className="mem-tab"
                aria-selected={tab === 'active'}
                onClick={() => setTab('active')}
              >
                <span>生效记忆</span>
                <span className="mem-tab-count">{list.items.length}</span>
              </button>
              <button
                type="button"
                role="tab"
                id="mem-tab-pending"
                aria-controls="mem-panel-pending"
                className="mem-tab"
                aria-selected={tab === 'pending'}
                onClick={() => setTab('pending')}
              >
                <span>待审建议</span>
                <span className={`mem-tab-count${pendingCount > 0 ? ' highlight' : ''}`}>{pendingCount}</span>
              </button>
            </div>

            {tab === 'active' ? (
              <section className="mem-section" id="mem-panel-active" role="tabpanel" aria-labelledby="mem-tab-active">
                <div className="mem-toolbar">
                  <div className="mem-search-wrap">
                    <Search size={14} className="mem-search-icon" aria-hidden />
                    <input
                      className="mem-search"
                      value={query}
                      aria-label="筛选记忆"
                      placeholder="搜索记忆…"
                      onChange={event => setQuery(event.target.value)}
                    />
                    {query && (
                      <button type="button" className="icon-button mem-search-clear" aria-label="清除搜索" onClick={() => setQuery('')}>
                        <X size={13} aria-hidden />
                      </button>
                    )}
                  </div>

                  <div className="mem-filters">
                    <div className="mem-seg" role="group" aria-label="作用域筛选">
                      {SCOPE_OPTIONS.map(option => (
                        <button
                          key={option.value}
                          type="button"
                          className="mem-seg-btn"
                          aria-pressed={scope === option.value}
                          onClick={() => setScope(option.value)}
                        >
                          {option.label}
                        </button>
                      ))}
                    </div>
                    <select
                      className="mem-select"
                      aria-label="类别筛选"
                      value={category}
                      onChange={event => setCategory(event.target.value as Category | '')}
                    >
                      <option value="">全部类别</option>
                      {CATEGORY_CHOICES}
                    </select>
                  </div>
                </div>

                {filteredItems.length === 0 ? (
                  <div className="mem-empty compact">
                    <p className="mem-empty-title">
                      {query || scope !== 'all' || category ? '没有匹配的记忆' : '暂无已保存记忆'}
                    </p>
                    <p className="mem-empty-desc">
                      {query || scope !== 'all' || category
                        ? '可调整筛选条件或清空搜索关键词。'
                        : '点击右上角「新增记忆」，或在对话中使用 /remember 记录常用约定。'}
                    </p>
                  </div>
                ) : (
                  <ul className="mem-list" aria-label="已确认记忆">
                    {filteredItems.map(item => {
                      const titleText = item.title.trim();
                      const summaryText = item.summary.trim();
                      const displayTitle = titleText || summaryText || '未命名记忆';
                      const showSummary = Boolean(titleText && summaryText && titleText !== summaryText);
                      const hasFullText = Boolean(item.content.trim()) && item.content.trim() !== summaryText && item.content.trim() !== displayTitle;
                      const policyOpen = policyOpenId === item.id;
                      const isForgetting = forgetting === item.id;
                      const pausedFlags = [
                        !item.allowL0Injection && '不自动注入',
                        !item.allowToolRetrieval && '不参与检索',
                      ].filter(Boolean) as string[];

                      return (
                        <li key={item.id} className="mem-row">
                          <div className="mem-row-main">
                            <div className="mem-row-body">
                              <div className="mem-row-title-line">
                                <span className="mem-row-title">{displayTitle}</span>
                                <span className="mem-pill">{item.scope === 'global' ? '全局' : '工作区'}</span>
                                <span className="mem-pill">{CATEGORY_NAMES[item.category]}</span>
                                {pausedFlags.map(label => (
                                  <span key={label} className="mem-pill muted">{label}</span>
                                ))}
                              </div>
                              {showSummary && (
                                <p className="mem-row-summary">{summaryText}</p>
                              )}
                              {hasFullText && (
                                <details className="mem-row-fulltext">
                                  <summary>展开全文</summary>
                                  <p>{item.content}</p>
                                </details>
                              )}
                            </div>

                            <div className="mem-row-actions">
                              <button
                                type="button"
                                className={`text-button mem-action-btn${policyOpen ? ' active' : ''}`}
                                aria-expanded={policyOpen}
                                onClick={() => setPolicyOpenId(policyOpen ? '' : item.id)}
                              >
                                <SlidersHorizontal size={13} aria-hidden />
                                <span>策略</span>
                              </button>
                              <button
                                type="button"
                                className="text-button mem-forget-btn"
                                aria-expanded={isForgetting}
                                disabled={busy}
                                onClick={() => {
                                  setPolicyOpenId('');
                                  setForgetting(isForgetting ? '' : item.id);
                                }}
                              >
                                <Trash2 size={13} aria-hidden />
                                <span>遗忘</span>
                              </button>
                            </div>
                          </div>

                          {policyOpen && (
                            <div className="mem-policy-panel" role="group" aria-label={`${displayTitle} 注入策略`}>
                              <div className="mem-policy-flags">
                                {FLAG_LABELS.map(([flag, label, desc]) => (
                                  <label key={flag} className="mem-switch" title={desc}>
                                    <input
                                      type="checkbox"
                                      aria-label={`${displayTitle} ${label}`}
                                      checked={item[flag]}
                                      disabled={busy}
                                      onChange={event => void changeItem(item, 'policy', { [flag]: event.target.checked })}
                                    />
                                    <span className="mem-switch-track" aria-hidden />
                                    <span>{label}</span>
                                  </label>
                                ))}
                              </div>
                              <span className="mem-policy-stat">
                                检索命中 {item.hitCount} 次 / 关联回执 {item.evidenceCount} 条
                              </span>
                            </div>
                          )}

                          {isForgetting && (
                            <div className="mem-confirm-bar" role="group" aria-label="确认遗忘">
                              <AlertTriangle size={14} aria-hidden />
                              <span>遗忘后将从后续检索移除，并使包含此条目的冻结快照失效。</span>
                              <div className="mem-confirm-actions">
                                <button type="button" className="button" onClick={() => setForgetting('')}>取消</button>
                                <button
                                  type="button"
                                  className="button mem-danger-confirm"
                                  disabled={busy}
                                  onClick={async () => {
                                    if (await changeItem(item, 'forget')) setForgetting('');
                                  }}
                                >
                                  确认遗忘
                                </button>
                              </div>
                            </div>
                          )}
                        </li>
                      );
                    })}
                  </ul>
                )}
              </section>
            ) : (
              <section className="mem-section" id="mem-panel-pending" role="tabpanel" aria-labelledby="mem-tab-pending">
                {list.pending.length === 0 ? (
                  <div className="mem-empty compact">
                    <p className="mem-empty-title">暂无待审建议</p>
                    <p className="mem-empty-desc">助手提炼出新的候选记忆或检测到与现有条目冲突时，会汇集在这里等待你确认。</p>
                  </div>
                ) : (
                  <ul className="mem-list" aria-label="待审记忆">
                    {list.pending.map(item => {
                      const isConflict = item.status === 'conflict_pending';
                      return (
                        <li key={item.id} className="mem-row mem-pending-row">
                          <div className="mem-row-main">
                            <div className="mem-row-body">
                              <div className="mem-row-title-line">
                                <span className="mem-row-title">{item.title}</span>
                                <span className={`chip ${isConflict ? 'warn' : 'info'}`}>
                                  {isConflict ? '冲突待裁决' : '待确认候选'}
                                </span>
                              </div>
                              <p className="mem-row-summary">{item.content}</p>
                              {item.conflictWith && (
                                <div className="mem-conflict-box">
                                  <span className="mem-conflict-label">现行记忆（{item.conflictWith.title}）</span>
                                  <span>{item.conflictWith.summary}</span>
                                </div>
                              )}
                            </div>

                            <div className="mem-pending-actions">
                              <button
                                type="button"
                                className="button primary"
                                disabled={busy}
                                onClick={() => void changeItem(item, 'confirm')}
                              >
                                <Check size={13} aria-hidden />
                                <span>{isConflict ? '采用新条目' : '确认采纳'}</span>
                              </button>
                              <button
                                type="button"
                                className="button"
                                disabled={busy}
                                onClick={() => void changeItem(item, 'reject')}
                              >
                                忽略
                              </button>
                            </div>
                          </div>
                        </li>
                      );
                    })}
                  </ul>
                )}
              </section>
            )}

            <details className="mem-audit-drawer">
              <summary className="mem-audit-summary">
                <ChevronRight size={14} className="mem-audit-chev" aria-hidden />
                <span className="mem-audit-title">上下文注入快照（L0）与审计指标</span>
                <span className="mem-audit-meta">
                  {snapshot ? (
                    <>
                      <span>纪元 {snapshot.epoch}</span>
                      <span>{snapshot.tokenCount} / {snapshot.budgetTokens} Token</span>
                    </>
                  ) : (
                    <span>尚无冻结快照</span>
                  )}
                </span>
              </summary>

              <div className="mem-audit-body">
                <dl className="mem-audit-metrics" aria-label="记忆健康摘要">
                  <div><dt>已确认</dt><dd>{list.metrics.confirmedCount}</dd></div>
                  <div><dt>已遗忘</dt><dd>{list.tombstoneCount}</dd></div>
                  <div><dt>L0 重建</dt><dd>{list.metrics.l0Rebuilds}</dd></div>
                  <div><dt>检索命中</dt><dd>{list.metrics.retrievalHits}</dd></div>
                  <div><dt>避坑信号</dt><dd>{list.pitfallSignals.length}</dd></div>
                </dl>

                <div className="mem-snapshot-head">
                  <span>冻结 L0 快照</span>
                  <label className="mem-inline-field">
                    <span>会话</span>
                    <select className="mem-select" value={sessionId} onChange={event => setSessionChoice(event.target.value)}>
                      {!threads.length && <option value="">暂无会话</option>}
                      {threads.map(item => <option key={item.id} value={item.id}>{item.title || item.id}</option>)}
                    </select>
                  </label>
                </div>

                {!snapshot ? (
                  <p className="mem-audit-note">该会话尚未编译冻结快照。</p>
                ) : (
                  <>
                    <div className="mem-token-bar-row">
                      <span>纪元 {snapshot.epoch} / {snapshot.itemCount} 条</span>
                      <div className="mem-token-track" aria-hidden>
                        <span className="mem-token-fill" style={{ width: `${tokenRatio}%` }} />
                      </div>
                      <span className="mem-token-num">{snapshot.tokenCount} / {snapshot.budgetTokens} Token</span>
                    </div>
                    {snapshot.invalidatedAt ? (
                      <p className="mem-audit-note">快照已失效，下一次启用记忆的任务将自动重建。</p>
                    ) : snapshot.renderedText ? (
                      <pre className="mem-snapshot-pre">{snapshot.renderedText}</pre>
                    ) : (
                      <p className="mem-audit-note">快照已冻结，当前没有纳入的记忆。</p>
                    )}
                  </>
                )}
              </div>
            </details>
          </>
        )}
      </div>
    </div>
  );
}
