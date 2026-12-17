import { useEffect, useState } from 'react';
import { BookMarked, Check, FileStack, Layers3, RefreshCw, Search, Trash2 } from 'lucide-react';
import type { Skill } from '@axis/protocol';
import { socket } from '../../lib/socket';
import type { Audit, Evaluation, Queue } from '../skills/CodexAudit';
import { CATEGORY_NAMES, type MemoryList } from '../memory/types';

export type Source = { name: string; kind: string };

export function Skills({ workspaceId }: { workspaceId: string }) {
  const [version, refresh] = useState(0);
  const [skills, setSkills] = useState<Skill[]>();
  const [data, setData] = useState<[Audit, Queue, {items: Evaluation[]}]>();
  const [error, setError] = useState('');
  useEffect(() => {
    let live = true;
    setData(undefined);
    setError('');
    void Promise.all([socket.request<Audit>('codex.audit'), socket.request<Queue>('codex.proposals'),
      socket.request<{items: Evaluation[]}>('codex.runs')]).then(result => {
      if (live) setData(result);
    }, () => { if (live) setError('无法读取 Codex 账本，请核对本机扫描状态。'); });
    void socket.request<{skills: Skill[]}>('skill.list', { workspaceId }).then(result => {
      if (live) setSkills(result.skills);
    }, () => { if (live) setError('无法读取工作区技能。'); });
    return () => { live = false; };
  }, [workspaceId, version]);
  const summary = data?.[0].summary;
  return <div className="cp-scroll">
    <div className="cp-heading"><h2>Codex 体检</h2>
      <button onClick={() => refresh(x => x+1)}><RefreshCw size={13}/>重新读取</button>
    </div>
    {error && <p role="alert">{error}</p>}
    {summary?.total ? <section className="cp-card">
      <div className="cp-metrics">
        <div>活跃自定义<strong>{summary.activeCustomTotal}</strong></div>
        <div>元数据 Token 估算<strong>{summary.activeCustomMetadataTokens.toLocaleString()}</strong></div>
      </div>
      <div className="cp-stats">
        <span>宿主停用 <b>{summary.hostDisabledCount}</b></span>
        <span>.curated 缓存 <b>{summary.catalogCuratedCount}</b></span>
        <span>活跃分叉 <b>{summary.activeForks}</b></span>
        <span>活跃触发冲突 <b>{summary.activeOverlaps}</b></span>
      </div>
      <small>上次快照 · 按启用配置与触发词估算</small>
    </section> : !error && <p>{summary ? '暂无快照，请运行 axis-skills scan 后重新读取。' : '读取中…'}</p>}
    {data && <>
      <div className="cp-heading"><h2>最近隔离对照</h2><small>EVOLVE_SKILL</small></div>
      {!data[2].items.length && <p>还没有隔离对照记录。</p>}
      {data[2].items.map(r => {
        const h = r.metrics.HOLDOUT;
        return <article key={r.runId} className="cp-card">
          <div className="cp-line"><strong>{r.name}</strong><span className="cp-source">{r.gateVerdict ?? r.status}</span></div>
          <p>E3 {r.evidence.E3}　E4 {r.evidence.E4}　E5 {r.evidence.E5}
            {r.evidence.unknown > 0 && '　未决 ' + r.evidence.unknown}</p>
          {h && r.evidence.E5 > 0 ? <div className="cp-holdout">
            {([['无技能',h.NO_SKILL],['基线',h.BASELINE],['候选',h.CANDIDATE]] as const).map(([label,row]) =>
              <div key={label}><small>{label}</small><b>{row.passed}/{row.count}</b>
                <progress value={row.passed} max={row.count} aria-label={label + '留出集通过率'}/></div>)}
          </div> : <p>留出集对照未完成</p>}
          <small>留出集通过率 · {r.runnerKind === 'mock' ? '离线模拟' : r.runnerKind}{r.dryRun && ' · 干跑'}</small>
        </article>;
      })}
      <div className="cp-heading"><h2>待审提案</h2><small>{data[1].items.length} 项</small></div>
      {!data[1].items.length && <p>暂无待审提案。</p>}
      {data[1].items.map(p => <div className="cp-row" key={p.id}>
        <FileStack size={15}/><span>{p.skillKey}</span><small>#{p.id} · {p.proposalType}</small></div>)}
    </>}
    <div className="cp-heading"><h2>工作区技能</h2><small>{skills?.length ?? '…'} 项</small></div>
    {skills?.length === 0 && <p>当前工作区未导入技能。</p>}
    {skills?.map(s => <div className="cp-row" key={s.id}><Layers3 size={15}/><span>{s.name}</span>
      <small>v{s.version} · {s.status === 'archived' ? '已归档' : '启用'}</small></div>)}
  </div>;
}

export function Knowledge({ workspaceId, sources }: {workspaceId: string; sources?: Source[]}) {
  const [list, setList] = useState<MemoryList>();
  const [query, search] = useState('');
  const [confirm, setConfirm] = useState('');
  const [error, setError] = useState('');
  const [busy, setBusy] = useState(false);
  const [version, refresh] = useState(0);
  useEffect(() => {
    let live = true;
    void socket.request<MemoryList>('memory.list', { workspaceId, scope: 'workspace' }).then(value => {
      if (live) { setList(value); setBusy(false); setError(''); }
    }, () => { if (live) { setError('无法读取工作区记忆。'); setBusy(false); } });
    return () => { live = false; };
  }, [workspaceId, version]);
  const review = async (memoryId: string, action: 'confirm'|'forget') => {
    setBusy(true);
    try {
      await socket.request('memory.'+action, { workspaceId, memoryId });
      setConfirm('');
      refresh(v => v+1);
    } catch (e) {
      setError(e instanceof Error ? e.message : '未能更新记忆，请重试。');
      setBusy(false);
    }
  };
  const items = list?.items.filter(m => [m.title, m.summary, m.content].join(' ').toLowerCase().includes(query.trim().toLowerCase()));
  const vault = list && [...list.items, ...list.pending].filter(m => m.source === 'vault_readonly');
  return <div className="cp-scroll">
    <label className="cp-search"><Search size={16}/><input type="search" aria-label="搜索已确认记忆"
      placeholder="搜索已确认记忆" value={query} onChange={e => search(e.target.value)}/></label>
    {error && <p role="alert">{error}</p>}
    <div className="cp-heading"><h2>待审记忆</h2><small>{list?.pending.length ?? '…'} 条</small></div>
    {list?.pending.length === 0 && <p>没有待确认的记忆。</p>}
    {list?.pending.map(m => <article className="cp-card" key={m.id}>
      <strong>{m.title}</strong><p>{m.content || m.summary}</p>
      {m.conflictWith && <p>确认将替代「{m.conflictWith.title}」</p>}
      {confirm === m.id ? <div className="cp-line"><small>从后续检索中移除？</small>
        <button className="button" onClick={() => setConfirm('')}>取消</button>
        <button className="button" disabled={busy} onClick={() => void review(m.id,'forget')}>确认遗忘</button>
      </div> : <div className="cp-line"><small>{CATEGORY_NAMES[m.category]}</small>
        <button className="button" disabled={busy} onClick={() => setConfirm(m.id)}><Trash2 size={13}/>遗忘</button>
        <button className="button primary" disabled={busy} onClick={() => void review(m.id,'confirm')}><Check size={14}/>确认</button>
      </div>}
    </article>)}
    <div className="cp-heading"><h2>已确认</h2><small>{items?.length ?? '…'} 条</small></div>
    {items?.length === 0 && <p>{query ? '没有匹配的记忆。' : '暂无已确认记忆。'}</p>}
    {items?.map(m => <article className="cp-card" key={m.id}>
      <div className="cp-line"><strong>{m.title}</strong><small>{CATEGORY_NAMES[m.category]}</small></div>
      <p>{m.summary || m.content}</p>
    </article>)}
    <div className="cp-heading"><h2>只读资料源</h2><small>{sources?.length ?? '…'} 个挂载</small></div>
    {sources?.map((source,i) => <div className="cp-row" key={i}><BookMarked size={15}/><span>{source.name}</span>
      <small>{source.kind === 'skills' ? '技能' : '知识库'}</small></div>)}
    {vault && <p>Obsidian Vault · 已导入 {vault.filter(m => m.status==='confirmed').length} 条，待审 {vault.filter(m => m.status!=='confirmed').length} 条</p>}
  </div>;
}
