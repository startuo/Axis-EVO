import { useState } from 'react';
import { useSocket } from '../hooks/useSocket';
import { SKILL_HEALTH_LABEL, type Constellation, type ConstellationNode, type EvolutionCycle } from '../lib/constellation';
import { ConfirmButton } from './ConfirmButton';
import { FeedbackForm } from '../views/skills/FeedbackForm';

const observations: Record<string, string> = {
  SOURCE_TOOL_FAILURE_REQUIRES_REVIEW: '来源回合含工具失败，需先核对执行环境。',
  SOURCE_EXECUTION_NOT_CONFIRMED: '来源回合缺少已完成的执行回执。',
  NO_EXPLICIT_USER_CHECKS: '缺少可验证的固定检查。',
  POLICY_REQUIRES_OBSERVATION: '当前策略要求用户审阅。',
};

type Props = {
  node: ConstellationNode; data: Constellation; workspaceId: string;
  onRefresh: () => void; onSelect: (node: ConstellationNode) => void;
};

export function ConstellationDetails({ node, data, workspaceId, onRefresh, onSelect }: Props) {
  const { request } = useSocket();
  const [notice, setNotice] = useState('');
  const [busy, setBusy] = useState(false);
  const [triage, setTriage] = useState<Extract<ConstellationNode, { kind: 'evidence' }>>();
  const [comment, setComment] = useState('');
  const [pruneOpen, setPruneOpen] = useState(false);
  const adjacent = new Set(data.edges.flatMap(edge => edge.source === node.id ? [edge.target]
    : edge.target === node.id ? [edge.source] : []));
  const linked = data.nodes.filter(item => adjacent.has(item.id));
  const versions = data.nodes.filter(item => item.kind === 'skill_version' && node.kind === 'skill' && item.skillId === node.skillId);
  const cycles = data.nodes.filter((item): item is EvolutionCycle => item.kind === 'evolution_cycle'
    && node.kind === 'skill' && item.skillId === node.skillId);
  const evidence = node.kind === 'evidence' ? [node] : linked.filter(item => item.kind === 'evidence');
  const targets = node.kind === 'skill' ? data.nodes.filter(item => item.kind === 'evidence' && item.skillId === node.id) : evidence;
  const audit = 'audit' in node ? node.audit : undefined;
  const risks = audit && (audit.healthStatus !== 'LEAN' || audit.conflict);
  const overlaps = data.edges.filter(edge => edge.kind === 'SKILL_TRIGGER_OVERLAP' && (edge.source === node.id || edge.target === node.id));

  async function act(method: string, payload: Record<string, unknown>, success: string) {
    setBusy(true);
    setNotice('');
    try {
      await request(method, { workspaceId, ...payload });
      setTriage(undefined);
      setNotice(success);
      onRefresh();
    } catch (error) {
      setNotice(error instanceof Error ? error.message : String(error));
    } finally { setBusy(false); }
  }
  function verdict(cycle: EvolutionCycle) {
    return <>
      {cycle.canPrune && <button className="button" disabled={busy} onClick={() => void act('skill.prune',
        { cycleId: cycle.id, confirm: true }, '已采用通过固定检查的剪枝候选。')}>采用 PRUNE</button>}
      {cycle.retireRecommended && <ConfirmButton label="归档 RETIRE" confirmLabel="确认停用此 Skill" disabled={busy}
        onConfirm={() => void act('skill.archive', { cycleId: cycle.id, confirm: true }, '已归档 Skill。')}>归档 RETIRE</ConfirmButton>}
    </>;
  }
  function links(items: ConstellationNode[]) {
    return <div className="constellation-detail-links">{items.map(item =>
      <button type="button" className="button" key={item.id} onClick={() => onSelect(item)}>{item.label}{item.kind === "evidence" ? ` #${item.id.slice(-8)}` : ""}</button>)}</div>;
  }

  return <div className="constellation-detail">
    {audit && <section className="constellation-health" aria-label="Skill 健康体检">
      <h4>{SKILL_HEALTH_LABEL[audit.healthStatus]}{audit.conflict && audit.healthStatus !== 'CONFLICT_RISK' ? ' / 触发冲突' : ''}</h4>
      <p>{audit.tokenCount.toLocaleString()} Token / 脚手架 {Math.round(audit.scaffoldingRatio * 100)}% / {audit.hardRuleCount} 条硬约束</p>
      {overlaps.slice(0, 6).map(edge => {
        const peer = data.nodes.find(item => item.id === (edge.source === node.id ? edge.target : edge.source));
        return peer && <p key={peer.id}><button type="button" className="text-button" onClick={() => onSelect(peer)}>{peer.label}</button>
          {Math.round((edge.similarity ?? 0) * 100)}% {edge.keywords?.join('、')}</p>;
      })}
      {risks && node.kind === 'skill' && !node.archived && (node.auditSources?.length
        ? <><button type="button" className="button" aria-expanded={pruneOpen}
            onClick={() => setPruneOpen(value => !value)}>
            {audit.healthStatus === 'RETIRE_CANDIDATE' ? '发起 AS-ASE 退场评估' : '发起 AS-ASE PRUNE 评估'}
          </button>
          {pruneOpen && <FeedbackForm skill={{ id: node.skillId }} auditSources={node.auditSources} onSubmitted={onRefresh} />}
        </>
        : <p>发起评估需要此 Skill 的可核对交付回执。</p>)}
      {risks && cycles.filter(cycle => cycle.canPrune || cycle.retireRecommended).slice(0, 1).map(cycle =>
        <div key={cycle.id}>{verdict(cycle)}</div>)}
    </section>}
    {node.kind === 'skill_discovery' && <>
      <p>已发现 SKILL.md，待导入版本链。</p>
      <button className="button" type="button" disabled={busy} onClick={() => void act('skill.import',
        { sourceId: node.sourceId, path: node.path }, '已导入 Skill，刷新后可查看版本链。')}>导入 Skill</button>
    </>}
    {node.kind === 'skill' && <>
      <p>v{node.version} {node.archived ? '已归档' : '当前版本'}，
        {node.tokenDelta < 0 ? '节省 ' : node.tokenDelta > 0 ? '增加 ' : '变化 '}
        {Math.abs(node.tokenDelta)} Token</p>
      {versions.length > 0 && <><h4>版本 Token 曲线</h4>
        <ol className="constellation-token-trend">{versions.map(item => item.kind === 'skill_version' &&
          <li key={item.id}><button className="text-button" onClick={() => onSelect(item)}>{item.label}</button>
            <meter max={Math.max(1, ...versions.map(version => version.kind === 'skill_version' ? version.tokens : 0))}
              value={item.tokens} aria-label={`${item.label} Token`} /> {item.tokens}</li>)}</ol></>}
      {cycles.length > 0 && <><h4>演化周期</h4>{links(cycles)}</>}
    </>}
    {node.kind === 'skill_version' && <>
      <p>{node.tokens} Token{node.preferred ? '，当前版本' : ''}</p>
      <h4>版本 Diff</h4>
      {node.diff ? <pre>{node.diff}</pre> : <p>此版本没有可比的父版本差异。</p>}
    </>}
    {node.kind === 'evolution_cycle' && <>
      <p>{node.status}{node.tokens ? `，${node.tokens.beforeTokens} → ${node.tokens.afterTokens} Token` : ''}</p>
      <h4>原版 / 候选 / 无 Skill</h4>
      <p>{node.outcome.status === 'MEASURED'
        ? `${node.outcome.referencePassed}/${node.outcome.total} / ${node.outcome.candidatePassed}/${node.outcome.total} / ${node.outcome.noSkillPassed ?? '未测'}${node.outcome.noSkillTotal == null ? '' : `/${node.outcome.noSkillTotal}`}`
        : node.outcome.status}</p>
      <h4>位置交换</h4>
      <p>{node.outcome.positionStatus ?? '未测'} {node.outcome.forward ?? ''} {node.outcome.reverse ?? ''}</p>
      {node.outcome.reasons.map(reason => <p key={reason}>{observations[reason] ?? reason}</p>)}
      {verdict(node)}
    </>}
    {node.kind === 'memory' && <>
      <p>{node.category}{node.l0 ? ' / 冻结 L0' : ''}</p>
      <p className="constellation-memory-text">{node.content || node.summary}</p>
      {['candidate', 'conflict_pending'].includes(node.status) &&
        <button className="button" disabled={busy} onClick={() => void act('memory.confirm', { memoryId: node.id }, '已确认晋升。')}>确认晋升</button>}
      <ConfirmButton label="遗忘" confirmLabel="确认遗忘此条记忆" disabled={busy}
        onConfirm={() => void act('memory.forget', { memoryId: node.id }, '已遗忘。')}>遗忘</ConfirmButton>
    </>}
    {node.kind === 'evidence' && <><p>{node.status}</p><p className="constellation-memory-text">{node.detail}</p><code>{node.turnId}</code></>}
    {linked.length > 0 && <><h4>关联星点</h4>{links(linked)}</>}
    {targets.filter(item => item.kind === 'evidence' && item.skillId && item.triageReady).slice(0, 4).map(item =>
      item.kind === 'evidence' && <button type="button" key={item.id} className="button"
        onClick={() => { setTriage(item); setComment(node.kind === 'memory' ? node.summary : item.detail); }}>
        基于{item.label} #{item.id.slice(-8)} 发起 AS-ASE
      </button>)}
    {triage && <form className="constellation-triage" onSubmit={event => {
      event.preventDefault();
      void act('skill.feedback', { turnId: triage.turnId, skillId: triage.skillId,
        rating: 'negative', scope: 'REUSABLE_PREFERENCE', comment: comment.trim() }, '已向 AS-ASE 提交回执分诊。');
    }}>
      <label>复用问题描述<textarea value={comment} onChange={event => setComment(event.target.value)}
        maxLength={4096} required rows={3} /></label>
      <p>提交后按当前演化策略运行，启用模型评估时可能使用已配置的模型。</p>
      <button className="button primary" disabled={busy || !comment.trim()}>提交分诊</button>
      <button type="button" className="button" onClick={() => setTriage(undefined)}>取消</button>
    </form>}
    {notice && <p role="status">{notice}</p>}
  </div>;
}
