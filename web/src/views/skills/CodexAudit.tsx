import { useEffect, useState } from 'react';
import { RefreshCw } from 'lucide-react';
import { useSocket } from '../../hooks/useSocket';

type Entry = { name: string; metadataTokens: number; sourceAlias: string };
type Audit = {
  days: number;
  summary: Record<string, number>;
  coverage: { logFiles: number; skippedLines: number };
  duplicates: { name: string; kind: 'FORK' | 'IDENTICAL'; crossRoot: boolean }[];
  conflicts: { a: string; b: string; similarity: number; keywords: string[] }[];
  zombies: Entry[];
  top15: Entry[];
};
type Queue = { items: { skillKey: string; proposalType: string; id: number }[] };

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
  const [data, setData] = useState<[Audit, Queue]>();
  const [failed, setFailed] = useState(false);
  useEffect(() => {
    let active = true;
    setFailed(false);
    setData(undefined);
    void Promise.all([request<Audit>('codex.audit'), request<Queue>('codex.proposals')])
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
          ['技能目录', s.total], ['元数据 Token 估算', s.metadataTokens],
          ['正文 Token 估算', s.bodyTokens], ['近 ' + report.days + ' 天活跃 · E2', s.active],
        ].map(([title, value]) => <div key={title}><dt>{title}</dt><dd>{value.toLocaleString()}</dd></div>)}</dl>
        <p>有效候选 {s.discovered} · 备份 {s.backups} · 日志 {report.coverage.logFiles} 份 · 跳过 {report.coverage.skippedLines} 行。
          触发重叠按描述估算，未见激活不能证明未使用。</p>
        <div className="cx-grid">
          <Findings title="重名与版本分叉" rows={report.duplicates.map(i =>
            [i.name, (i.crossRoot ? '跨根目录' : '同根目录') + (i.kind === 'FORK' ? ' · 分叉' : ' · 相同')])} />
          <Findings title="触发重叠" rows={report.conflicts.map(i =>
            [i.a + ' / ' + i.b, Math.round(i.similarity * 100) + '% · ' + i.keywords.slice(0, 3).join(' ')])} />
          <Findings title="高占用且未见激活" rows={report.zombies.map(i =>
            [i.name, i.sourceAlias + ' · ' + i.metadataTokens + ' Token'])} />
          <Findings title="待人工审核" rows={data[1].items.map(i => ['#' + i.id + ' ' + i.proposalType, i.skillKey])} />
        </div>
        <Findings title="元数据占用前 15 项" rows={report.top15.map(i =>
          [i.name, i.sourceAlias + ' · ' + i.metadataTokens + ' Token'])} />
      </>}
  </section>;
}
