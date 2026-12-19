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
type Candidate = {
  candidateId: string; strategy: string; selected: boolean; verdict: string;
  train: Result | null; lint: string[];
  policySnapshot?: { policyMode?: string };
};
export type Evaluation = {
  runId: string; name: string; track: string; runnerKind: string; dryRun: boolean;
  gateVerdict: string | null; status: string; evidence: { E3: number; E4: number; E5: number; unknown: number };
  metrics: { TRAIN?: { BASELINE?: Result }; HOLDOUT?: Record<'NO_SKILL' | 'BASELINE' | 'CANDIDATE', Result> };
  diagnostics: Record<string, number>; candidates: Candidate[];
  budgetUsed: { calls: number; usageUnknown: boolean };
};

const captions: Record<string, string> = {
  MISSED_TRIGGER: '漏触发', FALSE_POSITIVE: '误触发', WRONG_ROUTE: '路由错误',
  CHECK_FAILED: '校验失败', PARSE_ERROR: '解析失败', UNVERIFIED: '无法核验',
  surgical_fix: '局部修订', trigger_precision: '触发精调', compact_generalize: '精简泛化',
  file: '指定文件', legacy: '历史候选',
  TRAIN_NOT_SELECTED: '未入选', REJECT_REGRESSION: '出现退步', REJECT_BLOAT: '篇幅超限',
  REJECT_OVERFIT_LINT: '静态审查拦截', REJECT_OVERFIT: '留出集退步', REJECT_NO_GAIN: '未见增益',
  REJECT_UNKNOWN_UNRESOLVED: '证据不足', RETIRE_RECOMMENDED: '建议复核退役',
  STOPPED_BUDGET: '预算不足', PROMOTE_READY: '通过门控', RUNNING: '进行中',
};

function delta(after: number, before: number) {
  return (after - before).toLocaleString('zh-CN', { signDisplay: 'exceptZero' });
}

function fraction(result?: Result | null) {
  return result ? result.passed + '/' + result.count : '未评测';
}

function runnerLabel(kind: string) {
  if (kind === 'codex-cli') return 'Codex CLI';
  return kind === 'mock' ? '离线模拟' : kind + ' 协议';
}

function Evaluations({ items }: { items: Evaluation[] }) {
  const kinds = new Set(items.map(item => item.runnerKind));
  return <section className="cx-list cx-runs">
    <h3>最近隔离对照 <span>TRAIN / HOLDOUT</span></h3>
    {items.length === 0 && <p>暂无演化记录。通过 CLI 运行评测后，可在这里查看裁决。</p>}
    {items.map((run, index) => {
      const hold = run.metrics.HOLDOUT;
      const e = run.evidence;
      const verdict = run.gateVerdict ?? run.status;
      const failures = Object.entries(run.diagnostics);
      const policy = run.candidates[0]?.policySnapshot?.policyMode;
      return <details key={run.runId} open={index === 0}>
        <summary>
          <strong>{run.name}</strong>
          <span>{run.track === 'TRIGGER_ROUTE' ? '触发与路由' : '确定性沙盒'}</span>
          {policy === 'meta_eval' && <span>元留出评测</span>}
          {policy === 'adaptive' && <span>自适应选策</span>}
          <span>{runnerLabel(run.runnerKind)}{run.dryRun && ' / 干跑'}</span>
          <b title={verdict}>{captions[verdict] ?? verdict}</b>
        </summary>
        <div className="cx-receipt">
          <span title={run.runId}>运行 {run.runId.slice(0, 8)}</span>
          <span>调用 {run.budgetUsed.calls} 次{run.budgetUsed.usageUnknown && '，用量未确认'}</span>
          <span>E3 {e.E3} / E4 {e.E4} / E5 {e.E5}</span>
          {e.unknown > 0 && <span>未决 {e.unknown}</span>}
        </div>
        <div className="cx-comparison">
          <section>
            <h4>训练集筛选 <small>基线 {fraction(run.metrics.TRAIN?.BASELINE)}</small></h4>
            <div className="cx-receipt">
              {failures.map(([code,n]) => <span key={code} title={code}>{captions[code] ?? code} {n}</span>)}
              {!failures.length && <span>无已记录的基线失败项</span>}
            </div>
            {run.candidates.map(c => <div className="cx-candidate" key={c.candidateId} data-selected={c.selected}>
              <span title={c.strategy}>{captions[c.strategy] ?? c.strategy}</span>
              <span>{fraction(c.train)}</span>
              <span title={[c.verdict, ...c.lint].join(' / ')}>{c.selected ? '入选' : captions[c.verdict] ?? c.verdict}</span>
            </div>)}
          </section>
          <section>
            <h4>留出集裁决 <small>{verdict}</small></h4>
            {hold && e.E5 > 0 ? <>
              <div className="cx-arms">
                {([['无技能', hold.NO_SKILL], ['基线', hold.BASELINE], ['候选', hold.CANDIDATE]] as const).map(
                  ([name, result]) => <div key={name}><small>{name}</small>
                    <strong>{fraction(result)}</strong></div>)}
              </div>
              <small>候选相对基线的 Token 变化</small>
              <div className="cx-receipt">
                <span>全量上下文与输出 {delta(hold.CANDIDATE.allTokens, hold.BASELINE.allTokens)}</span>
                <span>非缓存计费 {delta(hold.CANDIDATE.uncachedTokens, hold.BASELINE.uncachedTokens)}</span>
              </div>
            </> : <p>{hold ? '存在未决结果，无法形成完整对照。' : '暂无完整留出集评测。'}</p>}
          </section>
        </div>
      </details>;
    })}
    {items.length > 0 && <p>分数为通过数 / 用例数。仅入选候选进入留出集。
      {kinds.has('codex-cli') && 'Codex CLI 按完成事件统计 Token，可能消耗订阅额度。'}
      {(kinds.has('openai') || kinds.has('anthropic')) && '协议记录按服务端返回用量统计。'}
      {kinds.has('mock') && '离线模拟按词法估算 Token，无实际计费。'}</p>}
  </section>;
}

type Outcomes = {
  trials: number; wins: number; consecutiveBadStreak: number; meanHoldoutPassDelta: number | null;
  meanMetadataTokenDelta: number | null;
};
export type MetaReport = {
  schemaVersion: number;
  items: {
    strategyId: string; family: string; version: number; state: string; mockOnly: boolean;
    stats: { real: Outcomes; mock: Outcomes };
  }[];
  priorityQueue: { skillKey: string; name: string; metadataTokens: number; untried: boolean; diagnosedRuns: number }[];
};

function OutcomesCell({ value }: { value: Outcomes }) {
  const gain = value.meanHoldoutPassDelta;
  const tokens = value.meanMetadataTokenDelta;
  return <div>{value.trials ? <>{value.wins} / {value.trials}
    <small>{gain == null ? '无留出对照' : (gain * 100).toLocaleString('zh-CN', {
      maximumFractionDigits: 1, signDisplay: 'exceptZero',
    }) + ' pp'}{tokens != null && ' / ' + tokens.toLocaleString('zh-CN', {
      maximumFractionDigits: 1, signDisplay: 'exceptZero',
    }) + ' Token'}</small></> : <small>暂无样本</small>}</div>;
}

export function MetaPanel({ report }: { report: MetaReport }) {
  return <section className="cx-list cx-meta" aria-label="元策略与跨轮收益">
    <h3>元策略与跨轮收益 <span>META_RSI</span></h3>
    {report.schemaVersion < 5 ? <p>旧账本暂无元策略。使用新版 CLI 执行扫描后查看。</p> : <>
      <div className="cx-meta-row cx-meta-head">
        <span>策略版本</span><span>真实执行统计</span><span>离线模拟统计</span><span>连续退步</span>
      </div>
      {report.items.map(s => <div className="cx-meta-row" key={s.strategyId}>
        <div><strong>{s.family} v{s.version}</strong>
          <span data-state={s.state}>{s.state}</span>{s.mockOnly && <small>仅模拟</small>}
        </div>
        <OutcomesCell value={s.stats.real} /><OutcomesCell value={s.stats.mock} />
        <div>{s.stats.real.consecutiveBadStreak}/3</div>
      </div>)}
      <p>首行是门控通过次数 / 已验证试验数。次行是留出通过率变化（百分点）和元数据 Token 变化的均值。仅真实执行计入连续退步。</p>
      <h4>推荐演进队列 <small>按真实记录排序</small></h4>
      {!report.priorityQueue.length && <small>暂无可推荐的自定义技能</small>}
      <ol>{report.priorityQueue.slice(0, 5).map(item => <li key={item.skillKey}>
        <span>{item.name}</span>
        <small>{item.metadataTokens} Token / {item.untried ? '尚未演进' : item.diagnosedRuns ? '基线失败 ' + item.diagnosedRuns + ' 轮' : '未见基线失败'}</small>
      </li>)}</ol>
    </>}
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
  const [data, setData] = useState<[Audit, Queue, { items: Evaluation[] }, MetaReport]>();
  const [failed, setFailed] = useState(false);
  useEffect(() => {
    let active = true;
    setFailed(false);
    setData(undefined);
    void Promise.all([request<Audit>('codex.audit'), request<Queue>('codex.proposals'),
      request<{ items: Evaluation[] }>('codex.runs'), request<MetaReport>('codex.meta')])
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
          <dt>{title} / {count} 份</dt><dd>{amount.toLocaleString()} <small>Token</small></dd>
        </div>)}</dl>
        <p>{s.total} 个目录 / {s.discovered} 份有效候选 / 元数据合计 {s.metadataTokens.toLocaleString()} Token。
          活跃自定义按配置估算，实际注入量未知。近 {report.days} 天有 {s.active} 份留下 E2 信号
          （{report.coverage.logFiles} 份日志，跳过 {report.coverage.skippedLines} 行）。</p>
        <MetaPanel report={data[3]} />
        <Evaluations items={data[2].items} />
        <div className="cx-grid">
          <Findings title="重名与版本分叉" rows={report.duplicates.map(i =>
            [i.name, (i.activeKind ? '同时启用' : i.includesCatalog ? '含缓存' : '含停用项') +
              ((i.activeKind ?? i.kind) === 'FORK' ? ' / 分叉' : ' / 相同')])} />
          <Findings title="触发重叠 / 静态估算" rows={report.conflicts.map(i =>
            [i.a + ' / ' + i.b, Math.round(i.similarity * 100) + '% / ' + i.keywords.slice(0, 3).join(' ')])} />
          <Findings title="高占用且未见激活 / 全目录" rows={report.zombies.map(i =>
            [i.name, i.sourceAlias + ' / ' + i.metadataTokens + ' Token'])} />
          <Findings title="待人工审核" rows={data[1].items.map(i => ['#' + i.id + ' ' + i.proposalType, i.skillKey])} />
        </div>
        <Findings title="元数据占用前 15 项" rows={report.top15.map(i =>
          [i.name, i.sourceAlias + ' / ' + i.metadataTokens + ' Token'])} />
      </>}
  </section>;
}
