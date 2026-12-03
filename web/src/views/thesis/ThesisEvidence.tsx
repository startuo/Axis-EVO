import { useState } from 'react';
import { Check, CircleAlert } from 'lucide-react';
import { evidenceData as evidence, percent } from './evidenceData';

function CacheCurve() {
  const [focus, setFocus] = useState(3);
  const { ephemeralHitRates: explicit, autoHitRates: auto } = evidence.m86Live;
  const x = (turn: number) => 28 + turn * 104;
  const y = (rate: number) => 145 - rate * 116;
  const line = (rates: number[]) => rates.map((rate, turn) => `${x(turn)},${y(rate)}`).join(' ');
  return <>
    <svg className="thesis-curve" viewBox="0 0 370 174" role="img" aria-label="四轮显式与自动 KV Cache 命中曲线">
      {[0, .5, 1].map(rate => <line className="thesis-gridline" key={rate} x1="23" x2="348" y1={y(rate)} y2={y(rate)} />)}
      <line className="thesis-focusline" x1={x(focus)} x2={x(focus)} y1="18" y2="145" />
      <polyline className="thesis-line auto" points={line(auto)} />
      <polyline className="thesis-line" points={line(explicit)} />
      {explicit.map((rate, i) => <g key={i}>
        <circle className="thesis-point" cx={x(i)} cy={y(rate)} r={i === focus ? 5 : 3} />
        <text x={x(i)} y="166" textAnchor="middle">T{i + 1}</text>
      </g>)}
    </svg>
    <div className="thesis-legend" aria-label="回合选择">
      {explicit.map((_, i) => <button key={i} className="button" aria-pressed={i === focus} onClick={() => setFocus(i)}>T{i + 1}</button>)}
      <span>显式 {percent(explicit[focus])} / 自动 {percent(auto[focus])}</span>
    </div>
  </>;
}

function ScaleEvidence() {
  const [selected, setSelected] = useState<'standard' | 'medium'>('standard');
  const { m10Memory, errorAnalysis } = evidence;
  const current = m10Memory[selected];
  const live = m10Memory.live && current.live;
  const { G1, G2 } = current.arms;
  const providerNet = live && G1.providerPromptTokens != null && G2.providerPromptTokens != null
    ? G1.providerPromptTokens - G2.providerPromptTokens : null;
  const net = providerNet ?? current.offlineNetSavings;
  const mediumAnalysis = live && selected === 'medium' ? errorAnalysis : null;
  return <>
    <div className="thesis-legend">
      {(['standard', 'medium'] as const).map(scale => <button key={scale} className="button" aria-pressed={scale === selected}
        onClick={() => setSelected(scale)}>{scale === 'standard' ? 'Standard' : 'Medium'} / {m10Memory[scale].noiseItemsPerCorpus} 噪声</button>)}
    </div>
    <p className="thesis-state">{live ? `LIVE VERIFIED / ${current.externalRequests} 次请求` : 'OFFLINE DRY-RUN / 供应商 Cache 未实测'}</p>
    <div className="thesis-table-wrap"><table>
      <thead><tr><th>实验臂</th><th>跨会话通过</th><th>{live ? '真实 Cache' : '离线前缀'}</th><th>{live ? '实测输入 Token' : '离线输入 Token'}</th></tr></thead>
      <tbody>{Object.entries(current.arms).map(([arm, row]) => <tr key={arm}>
        <th scope="row">{arm}</th><td>{row.passed}/{row.total}</td>
        <td>{live ? row.providerCacheHitRate == null ? '未测' : percent(row.providerCacheHitRate) : percent(row.offlinePrefixAverage)}</td>
        <td>{live ? row.providerPromptTokens?.toLocaleString() ?? '未测' : row.offlineInputTokens.toLocaleString()}</td>
      </tr>)}</tbody>
    </table></div>
    <p>{providerNet === null ? '离线口径' : '真实输入'}下 G2 相对 G1 {net < 0 ? '多用' : '节省'} {Math.abs(net).toLocaleString()} Token。</p>
    {mediumAnalysis && G1.providerPromptTokens != null && G1.providerPromptTokens > 0 && (
      <p>Medium 档 G2 相对 G1 的 Prompt Tokens 降低{' '}
        <strong>{(100 * mediumAnalysis.mediumPromptTokensSaved / G1.providerPromptTokens).toFixed(1)}%</strong>，
        非缓存输入降低 <strong>{mediumAnalysis.mediumUncachedEffectiveReductionPct.toFixed(1)}%</strong>。</p>
    )}
    {live && errorAnalysis && <details className="thesis-trace-table">
      <summary>G2 未通过案例分析</summary>
      <p>本档 {G2.total - G2.passed}/{G2.total} 个 G2 案例未通过。
        两档所有未通过案例的记忆检索精度均为 {errorAnalysis.retrievalPrecisionPct}%，
        但都因重复只读核验耗尽了每会话 {errorAnalysis.perSessionToolHopLimit} 步工具调用预算。</p>
    </details>}
    <p>通过 {Object.values(current.adversarial).filter(Boolean).length}/3 项安全不变量。检查覆盖工作区前置过滤、遗忘文本不在记忆索引以及防复活。</p>
  </>;
}

const humanChecks = [
  ['crossSessionRecallPassed', '新会话召回'], ['postForgetL0SnapshotClean', '遗忘后 L0 快照清理'],
  ['postForgetSessionRuleRetained', '保留其他有效约束'], ['inSessionPostForgetAckClean', '当前会话遗忘回执'],
] as const;
const traceLabels: Record<string, string> = {
  remember: 'S1 / 记住测试偏好', recall: 'S2 / 跨会话召回', forget: 'S2 / 遗忘',
  recheck: 'S3 / 复核记忆与历史',
};

export default function ThesisEvidence() {
  const { results, providerRequests, misleadingRejected, positionSwap, sameModelJudge } = evidence.m95Live;
  return <>
    <section className="thesis-feature" aria-labelledby="thesis-asase">
      <p className="thesis-kicker">M9.5 / 四臂消融</p>
      <h2 id="thesis-asase">AS-ASE 反迎合减法 Skill 自进化</h2>
      <dl className="thesis-metrics">
        <div><dt>真实调用</dt><dd>{providerRequests}</dd></div>
        <div><dt>拦截误导反馈</dt><dd>{misleadingRejected}/5</dd></div>
        <div><dt>位置交换零翻转</dt><dd>{positionSwap.comparable - positionSwap.flips}/{positionSwap.comparable}</dd></div>
      </dl>
      <div className="thesis-arm-chart">
        {Object.entries(results).map(([arm, row]) => <div key={arm} className={arm === 'G3' ? 'highlight' : undefined}>
          <strong>{arm}</strong><meter aria-label={`${arm} Token`} min={0} max={Math.max(...Object.values(results).map(result => result.tokens))} value={row.tokens} />
          <span>{row.tokens} Token</span><span>{row.passed}/{row.total} 通过</span>
        </div>)}
      </div>
      <p>相对 G1，G2 使用 {(results.G2.tokens / results.G1.tokens).toFixed(2)}× Token，G3 使用 {(results.G3.tokens / results.G1.tokens).toFixed(2)}×。
        G3 留出题通过 {results.G3.heldOutPassed}/{results.G3.heldOutTotal}。{sameModelJudge ? '裁判使用同模型的 Fresh Context，跨模型泛化待验证。' : '裁判口径以原实证为准。'}</p>
    </section>
    <div className="thesis-panels">
      <section><p className="thesis-kicker">M8.6 / qwen4-max</p><h2>服务端 KV Prompt Cache</h2><CacheCurve /></section>
      <section><p className="thesis-kicker">M10 / 三臂对照{evidence.m10Memory.live &&
        ` / ${evidence.m10Memory.standard.externalRequests + evidence.m10Memory.medium.externalRequests} 次真实调用`}</p>
        <h2>双规模记忆消融</h2><ScaleEvidence /></section>
    </div>
    <section className="thesis-trace">
      <p className="thesis-kicker">{evidence.humanHabitLive.live ? 'LIVE VERIFIED / qwen4-max' : '实证状态待核验'}</p>
      <h2>自然口语跨会话验证</h2>
      <ol className="thesis-trace-steps"><li>会话一 / 记住约束与测试偏好</li><li>会话二 / 召回并遗忘测试偏好</li>
        <li>会话三 / 复核 L0 与记忆索引</li></ol>
      <ul>{humanChecks.map(([key, label]) => <li key={key}>
        {evidence.humanHabitLive.checks[key] ? <Check size={16} aria-label="通过" /> : <CircleAlert size={16} aria-label="未通过" />}{label}</li>)}</ul>
      <p>会话一第 4 轮真实 Cache 命中 {percent(evidence.humanHabitLive.checks.sameSessionCacheHitRateT4)}。测试对象为记忆索引和冻结快照。第三会话仍能从历史记录引用原测试代号。</p>
      <details className="thesis-trace-table" open>
        <summary>脱敏回执摘录</summary>
        <div className="thesis-table-wrap"><table>
          <thead><tr><th>回合</th><th>终态</th><th>模型请求</th><th>KV Cache</th></tr></thead>
          <tbody>{evidence.humanHabitLive.trace.map(row => <tr key={row.step}>
            <th scope="row">{traceLabels[row.step]}{row.invalidatedSnapshots !== null && ` / 失效 ${row.invalidatedSnapshots} 个快照`}</th>
            <td>{row.completed ? '已完成' : '未确认'}</td><td>{row.requests}</td>
            <td>{row.cacheHitRate === null ? '未计量' : percent(row.cacheHitRate)}</td>
          </tr>)}</tbody>
        </table></div>
      </details>
    </section>
    <footer>脱敏数据快照 / {evidence.generatedAt}</footer>
  </>;
}
