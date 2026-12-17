import { useEffect, useState } from 'react';
import { RefreshCw } from 'lucide-react';
import { useSocket } from '../../hooks/useSocket';

type Entry = { name: string; metadataTokens: number; sourceAlias: string };
export type Audit = {
  days: number;
  summary: Record<string, number>;
  coverage: { logFiles: number; skippedLines: number };
  duplicates: { name: string; kind: 'FORK' | 'IDENTICAL'; activeKind: 'FORK' | 'IDENTICAL' | null; includesCatalog: boolean }[];
  conflicts: { a: string; b: string; similarity: number; keywords: string[] }[];
  zombies: Entry[];
  top15: Entry[];
};
export type Queue = { items: { skillKey: string; proposalType: string; id: number }[] };

type Result = { passed: number; count: number; allTokens: number; uncachedTokens: number };
export type Evaluation = {
  runId: string; name: string; track: string; runnerKind: string; dryRun: boolean;
  gateVerdict: string | null; status: string; evidence: { E3: number; E4: number; E5: number; unknown: number };
  metrics: { HOLDOUT?: Record<'NO_SKILL' | 'BASELINE' | 'CANDIDATE', Result> };
};

function delta(after: number, before: number) {
  return (after - before).toLocaleString('zh-CN', { signDisplay: 'exceptZero' });
}

function Evaluations({ items }: { items: Evaluation[] }) {
  return <section className="cx-list cx-runs">
    <h3>最近隔离对照 <span>EVOLVE_SKILL</span></h3>
    {items.length === 0 && <p>暂无演化记录。通过 CLI 运行评测后，可在这里查看裁决。</p>}
    {items.map(run => {
      const hold = run.metrics.HOLDOUT;
      const e = run.evidence;
      return <article key={run.runId}>
        <div><strong>{run.name}</strong> · {run.track === 'TRIGGER_ROUTE' ? '触发与路由' : '确定性沙盒'}
          <small>{run.runnerKind === 'mock' ? '离线模拟' : run.runnerKind}{run.dryRun && ' · 干跑'}</small>
        </div>
        <div><code>{run.gateVerdict ?? run.status}</code>
          <small>E3 {e.E3} · E4 {e.E4} · E5 {e.E5}{e.unknown > 0 && ' · 未决 ' + e.unknown}</small>
        </div>
        {hold && e.E5 > 0 ? <>
          <div>留出集通过率
            <small>{[hold.NO_SKILL, hold.BASELINE, hold.CANDIDATE].map(r => r.passed + '/' + r.count).join(' → ')}</small>
          </div>
          <div>候选相对基线 · Token
            <small>全量上下文与输出 {delta(hold.CANDIDATE.allTokens, hold.BASELINE.allTokens)}
              {' · '}非缓存计费 {delta(hold.CANDIDATE.uncachedTokens, hold.BASELINE.uncachedTokens)}</small>
          </div>
        </> : <div>未形成完整对照</div>}
      </article>;
    })}
    {items.length > 0 && <p>留出集依次为无技能、基线、候选。离线模拟按词法估算 Token，无实际计费。</p>}
  </section>;
}

function Findings({ title, rows }: { title: string; rows: [string, string][] }) {
  return <section className="cx-list">
    <h3>{title} <span>{rows.length}</span></h3>
    {rows.length === 0 ? <p>暂无记录</p> : <ul>{rows.map(([name, detail], index) =>
      <li key={index}><span>{name}</span><small>{detail}</small></li>)}</ul>}
  </section>;
}

export default function CodexAudit() {
  const { request } = useSocket();
  const [seq, reload] = useState(0);
  const [data, setData] = useState<[Audit, Queue, { items: Evaluation[] }]>();
  const [failed, setFailed] = useState(false);
  useEffect(() => {
    let active = true;
    setFailed(false);
    setData(undefined);
    void Promise.all([request<Audit>('codex.audit'), request<Queue>('codex.proposals'),
      request<{ items: Evaluation[] }>('codex.runs')])
      .then(result => { if (active) setData(result); }, () => { if (active) setFailed(true); });
    return () => { active = false; };
  }, [request, seq]);
  const report = data?.[0];
  const s = report?.summary;
  return <section className="sk-panel cx" aria-label="Codex 技能体检">
    <header>
      <div><h2>Codex 技能体检</h2>
        <p>仅查看本机上次扫描的快照。更新数据请运行 <code>axis-skills scan</code>。</p>
      </div>
      <button className="button" onClick={() => reload(v => v + 1)}><RefreshCw size={14} />重新读取</button>
    </header>
    {!report || !s?.total || !data
      ? <p role="status">{failed ? '无法读取本地账本，请核对连接后重试。' : report
        ? '还没有快照。完成首次扫描后，点击「重新读取」查看结果。' : '正在读取账本…'}</p>
      : <>
        <dl>{[
          ['活跃自定义元数据', s.activeCustomMetadataTokens, s.activeCustomTotal],
          ['宿主已停用', s.hostDisabledMetadataTokens, s.hostDisabledCount],
          ['.curated 缓存', s.catalogCuratedMetadataTokens, s.catalogCuratedCount],
        ].map(([title, amount, count]) => <div key={title}>
          <dt>{title} · {count} 份</dt><dd>{amount.toLocaleString()} <small>Token</small></dd>
        </div>)}</dl>
        <p>{s.total} 个目录 · {s.discovered} 份有效候选 · 元数据合计 {s.metadataTokens.toLocaleString()} Token。
          活跃自定义按配置估算，实际注入量未知。近 {report.days} 天有 {s.active} 份留下 E2 信号
          （{report.coverage.logFiles} 份日志，跳过 {report.coverage.skippedLines} 行）。</p>
        <Evaluations items={data[2].items} />
        <div className="cx-grid">
          <Findings title="重名与版本分叉" rows={report.duplicates.map(i =>
            [i.name, (i.activeKind ? '同时启用' : i.includesCatalog ? '含缓存' : '含停用项') +
              ((i.activeKind ?? i.kind) === 'FORK' ? ' · 分叉' : ' · 相同')])} />
          <Findings title="触发重叠 · 静态估算" rows={report.conflicts.map(i =>
            [i.a + ' / ' + i.b, Math.round(i.similarity * 100) + '% · ' + i.keywords.slice(0, 3).join(' ')])} />
          <Findings title="高占用且未见激活 · 全目录" rows={report.zombies.map(i =>
            [i.name, i.sourceAlias + ' · ' + i.metadataTokens + ' Token'])} />
          <Findings title="待人工审核" rows={data[1].items.map(i => ['#' + i.id + ' ' + i.proposalType, i.skillKey])} />
        </div>
        <Findings title="元数据占用前 15 项" rows={report.top15.map(i =>
          [i.name, i.sourceAlias + ' · ' + i.metadataTokens + ' Token'])} />
      </>}
  </section>;
}
