import { useState, type FormEvent } from 'react';
import type { Session, Workspace } from '@axis/protocol';
import { CATEGORY_NAMES, type Category, type MemoryFlag, type MemoryItem, type Scope } from './types';
import { useMemoryData } from './useMemoryData';
import './memory.css';

const CATEGORY_CHOICES = Object.entries(CATEGORY_NAMES).map(([value,label]) => (
  <option key={value} value={value}>{label}</option>
));
const FLAG_LABELS: Array<[MemoryFlag, string]> = [
  ['allowL0Injection', 'L0 注入'],
  ['allowToolRetrieval', '工具检索'],
  ['allowVaultExport', '允许 Vault 导出'],
];

export default function MemoryView({ workspaces, sessions, currentSession }: {
  workspaces: Workspace[]; sessions: Session[]; currentSession: Session | null;
}) {
  const [workspaceChoice, setWorkspaceChoice] = useState(currentSession?.workspaceId ?? '');
  const [sessionChoice, setSessionChoice] = useState(currentSession?.id ?? '');
  const [scope, setScope] = useState<Scope | 'all'>('all');
  const [category, setCategory] = useState<Category | ''>('');
  const [addOpen, setAddOpen] = useState(false);
  const [forgetting, setForgetting] = useState('');
  const workspace = workspaces.find(item => item.id === workspaceChoice) ?? workspaces[0];
  const workspaceId = workspace?.id ?? '';
  const threads = sessions.filter(item => item.workspaceId === workspaceId);
  const sessionId = threads.find(item => item.id === sessionChoice)?.id ?? threads[0]?.id ?? '';
  const data = useMemoryData(workspaceId, sessionId, scope, category);
  const { list, snapshot, busy, failure, mutate } = data;

  function changeItem(item: MemoryItem, action: string, changes?: Record<string, unknown>) {
    return mutate(`memory.${action}`, { memoryId: item.id, changes });
  }

  async function addMemory(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    const fields = new FormData(event.currentTarget);
    const item = Object.fromEntries(fields);
    if (!item.title) delete item.title;
    if (await mutate('memory.add', { item })) setAddOpen(false);
  }

  return <div className="memory-view" data-view="memory">
    <header className="memory-header">
      <h1>记忆</h1>
      {workspace && <div className="memory-actions">
        <label>工作区 <select value={workspaceId} onChange={event => {
          setWorkspaceChoice(event.target.value);
          setSessionChoice('');
          setForgetting('');
          setAddOpen(false);
        }}>
          {workspaces.map(item => <option key={item.id} value={item.id}>{item.name}</option>)}
        </select></label>
        <label><input type="checkbox" checked={workspace.memoryMode !== 'disabled'} disabled={busy}
          onChange={event => void mutate('workspace.setMemoryMode', { mode: event.target.checked ? 'enabled' : 'disabled' })} />
          启用会话记忆</label>
        <button type="button" className="button" onClick={data.refresh}>刷新</button>
      </div>}
    </header>
    {failure && <p className="memory-error" role="alert">{failure}</p>}
    {!workspace ? <p>授权工作区后即可管理记忆。</p> : !list ? <p role="status">正在读取记忆</p> : <>
      <dl className="memory-health" aria-label="记忆健康摘要">
        <div><dt>已确认</dt><dd>{list.metrics.confirmedCount}</dd></div>
        <div><dt>已遗忘</dt><dd>{list.tombstoneCount}</dd></div>
        <div><dt>L0 重建</dt><dd>{list.metrics.l0Rebuilds}</dd></div>
        <div><dt>检索命中</dt><dd>{list.metrics.retrievalHits}</dd></div>
        <div><dt>避坑信号</dt><dd>{list.pitfallSignals.length}</dd></div>
      </dl>

      <section className="memory-card" aria-labelledby="memory-snapshot-title">
        <div className="memory-heading">
          <h2 id="memory-snapshot-title">冻结 L0</h2>
          <label>当前会话 <select value={sessionId} onChange={event => setSessionChoice(event.target.value)}>
            {!threads.length && <option value="">暂无会话</option>}
            {threads.map(item => <option key={item.id} value={item.id}>{item.title || item.id}</option>)}
          </select></label>
        </div>
        {!snapshot ? <p>该会话尚未编译快照。</p> : <>
          <div className="memory-actions">
            <span>纪元 {snapshot.epoch}</span><span>{snapshot.itemCount} 条</span>
            <progress aria-label="L0 Token 占比" value={snapshot.tokenCount} max={snapshot.budgetTokens} />
            <span>{snapshot.tokenCount} / {snapshot.budgetTokens} tok</span>
          </div>
          {snapshot.invalidatedAt ? <p>快照已失效，下一次启用记忆的任务将重建。</p>
            : snapshot.renderedText ? <pre>{snapshot.renderedText}</pre> : <p>快照已冻结，当前没有纳入的记忆。</p>}
        </>}
      </section>

      <section className="memory-card" aria-labelledby="memory-items-title">
        <div className="memory-heading">
          <h2 id="memory-items-title">已确认记忆</h2>
          <div className="memory-actions">
            <label>作用域 <select value={scope} onChange={event => setScope(event.target.value as Scope | 'all')}>
              <option value="all">全部</option><option value="workspace">工作区</option><option value="global">全局</option>
            </select></label>
            <label>类别 <select value={category} onChange={event => setCategory(event.target.value as Category | '')}>
              <option value="">全部</option>{CATEGORY_CHOICES}
            </select></label>
            <button type="button" className="button" aria-expanded={addOpen} onClick={() => setAddOpen(open => !open)}>
              新增记忆
            </button>
          </div>
        </div>
        {addOpen && <form className="memory-form" onSubmit={addMemory}>
          <label>标题 <input name="title" maxLength={120} /></label>
          <label>作用域 <select name="scope" defaultValue="workspace">
            <option value="workspace">工作区</option><option value="global">全局</option>
          </select></label>
          <label>类别 <select name="category" defaultValue="fact">{CATEGORY_CHOICES}</select></label>
          <label>主题键 <input name="conflictKey" maxLength={120} /></label>
          <label className="memory-wide">正文 <textarea name="content" required maxLength={4096} rows={3} /></label>
          <button className="button primary" type="submit" disabled={busy}>保存记忆</button>
        </form>}
        {list.items.length === 0 ? <p>没有符合筛选条件的记忆。</p>
          : <ul className="memory-items" aria-label="已确认记忆">
            {list.items.map(item => <li key={item.id}>
              <div className="memory-item-text">
                <h3>{item.title}</h3>
                <span>{item.scope === 'global' ? '全局' : '工作区'} / {CATEGORY_NAMES[item.category]}</span>
                <p>{item.summary}</p>
                {item.content !== item.summary && <details><summary>全文</summary><p>{item.content}</p></details>}
                <span>命中 {item.hitCount} 次 / 回执 {item.evidenceCount} 条</span>
              </div>
              <div className="memory-actions">
                {FLAG_LABELS.map(([flag, name]) => <label key={flag}>
                  <input type="checkbox" aria-label={`${item.title} ${name}`} checked={item[flag]}
                    disabled={busy} onChange={event => void changeItem(item, 'policy', { [flag]: event.target.checked })} />
                  {name}
                </label>)}
                <button type="button" className="button" disabled={busy} onClick={() => setForgetting(item.id)}>遗忘</button>
              </div>
              {forgetting === item.id && <div className="memory-confirm" role="group" aria-label="确认遗忘">
                <p>将写入遗忘记录，并失效包含此条目的冻结快照。</p>
                <button type="button" className="button primary" disabled={busy} onClick={async () => {
                  if (await changeItem(item,'forget')) setForgetting('');
                }}>确认遗忘</button>
                <button type="button" className="button" onClick={() => setForgetting('')}>取消</button>
              </div>}
            </li>)}
          </ul>}
      </section>

      <section className="memory-card" aria-labelledby="memory-review-title">
        <h2 id="memory-review-title">待审记忆（{list.pending.length}）</h2>
        {list.pending.length ? <ul className="memory-items" aria-label="待审记忆">
          {list.pending.map(item => <li key={item.id}>
            <div className="memory-item-text">
              <h3>{item.title}</h3>
              <span>{item.status === 'conflict_pending' ? '待裁决冲突' : '待确认候选'}</span>
              <p>{item.content}</p>
              {item.conflictWith && <p>现行记忆（{item.conflictWith.title}） {item.conflictWith.summary}</p>}
            </div>
            <div className="memory-actions">
              <button type="button" className="button primary" disabled={busy} onClick={() => void changeItem(item,'confirm')}>确认晋升</button>
              <button type="button" className="button" disabled={busy} onClick={() => void changeItem(item,'reject')}>拒绝</button>
            </div>
          </li>)}
        </ul> : <p>暂无待审候选。</p>}
      </section>
    </>}
  </div>;
}
