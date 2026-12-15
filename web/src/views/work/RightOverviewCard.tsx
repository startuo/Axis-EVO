import { useCallback, useEffect, useRef, useState } from 'react';
import { BookOpen, FileCheck2, GitFork, MessageSquare, Plus, ShieldCheck, Sparkles } from 'lucide-react';
import { useConstellation } from '../../hooks/useConstellation';
import { useSocket, useSocketEvent } from '../../hooks/useSocket';
import type { WorkspaceSource } from '../settings/sections/WorkspaceSourcesSection';
import type { MemoryList } from '../memory/types';
import type { EvidenceArtifact, EvidenceEvent } from './EvidenceDrawer';
import type { PanelTarget, RightContext } from './rightWorkbenchTypes';

type Evidence = { events: EvidenceEvent[] };
type Outputs = { artifacts: EvidenceArtifact[]; unavailable: number };
const labels: Record<string, string> = { VERIFIED: '已核验', REJECTED: '未通过', UNVERIFIED: '证据不足' };

export default function RightOverviewCard({ workspace, session, conversation, sideSession, navigate, onOpen }: RightContext & {
  onOpen: (target: PanelTarget) => void;
}) {
  const { request } = useSocket();
  const { data } = useConstellation(workspace.id, session?.id);
  const [sources, setSources] = useState<WorkspaceSource[]>([]);
  const [vaultRules, setVaultRules] = useState<MemoryList['items']>([]);
  const [evidence, setEvidence] = useState<Evidence>();
  const [outputs, setOutputs] = useState<Outputs>();
  const [error, setError] = useState('');
  const epoch = useRef(0);
  const sourceEpoch = useRef(0);
  const sessionId = session?.id;
  const refreshEvidence = useCallback(() => {
    if (!sessionId) return;
    const id = ++epoch.current;
    void request<Evidence>('evidence.list', { workspaceId: workspace.id, sessionId })
      .then(result => { if (id === epoch.current) { setEvidence(result); setError(''); } },
        () => { if (id === epoch.current) setError('会话证据暂不可用。'); });
    void request<Outputs>('evidence.outputs', { sessionId })
      .then(result => { if (id === epoch.current) setOutputs(result); },
        () => { if (id === epoch.current) setError('输出核验暂不可用。'); });
  }, [request, workspace.id, sessionId, session?.status]);
  useEffect(() => {
    refreshEvidence();
    return () => { epoch.current++; };
  }, [refreshEvidence]);
  useSocketEvent(event => {
    if (event.type === 'turn.completed' && event.sessionId === sessionId) refreshEvidence();
  });
  useEffect(() => {
    const id = ++sourceEpoch.current;
    void request<{ sources: WorkspaceSource[] }>('workspace.sources', { workspaceId: workspace.id })
      .then(result => { if (id === sourceEpoch.current) setSources(result.sources.filter(source => source.enabled)); },
        () => { if (id === sourceEpoch.current) setError('资料来源暂不可用。'); });
    return () => { sourceEpoch.current++; };
  }, [request, workspace.id]);
  useEffect(() => {
    let active = true;
    void request<MemoryList>('memory.list', { workspaceId: workspace.id, scope: 'workspace',
      category: 'constraint', status: 'confirmed' }).then(result => {
      if (active) setVaultRules([...result.items, ...result.pending].filter(item => item.source === 'vault_readonly'));
    }, () => { if (active) setError('规则卡暂不可用。'); });
    return () => { active = false; };
  }, [request, workspace.id]);

  const stats = data?.stats;
  const lit = (stats?.pendingCycles ?? 0) > 0 || (stats?.pitfallSignals ?? 0) >= 2;
  const fresh = evidence?.events.filter(event => event.kind === 'fresh_verification') ?? [];
  const last = fresh.at(-1);
  const fixed = evidence?.events.filter(event => ['verification_result', 'host_delivery_check', 'task_contract_result'].includes(event.kind)) ?? [];
  const artifacts = outputs?.artifacts ?? [];

  return <div className="right-overview">
    <section className="right-card right-radar" data-lit={lit}>
      <h2><Sparkles size={17} aria-hidden /> Skill 自进化雷达</h2>
      <p className="right-radar-caption">AS-ASE 反迎合减法</p>
      {stats && <dl className="right-radar-stats">
        <div><dt>指令静态精简估算（非运行实测）</dt><dd>{stats.totalTokensSaved.toLocaleString()}</dd></div>
        <div><dt>待审演化</dt><dd>{stats.pendingCycles}</dd></div>
        <div><dt>避坑信号</dt><dd>{stats.pitfallSignals}</dd></div>
      </dl>}
      <ul className="right-rows">{data?.activeInConversation.map(skill =>
        <li key={skill.skillId}><span>{skill.label}</span><span className="chip muted">v{skill.version}</span></li>)}</ul>
      {!data?.activeInConversation.length && <p>{session ? '本会话尚无 Skill 激活回执' : '选中会话后可查看已激活 Skill'}</p>}
      <button className="button" onClick={() => navigate('skills', 'constellation')}><GitFork size={15} /> 打开演化评审</button>
    </section>
    <section className="right-card">
      <h2><FileCheck2 size={16} aria-hidden /> 输出内容 <span className="chip muted">{artifacts.length}</span></h2>
      {artifacts.length ? <ul className="right-rows">{artifacts.map(artifact =>
        <li key={artifact.id}><button className="text-button" onClick={() => onOpen({ kind: 'artifact',
          label: artifact.path.split('/').at(-1) ?? '交付物', value: artifact.id })}>{artifact.path}</button>
          <span className="chip muted">{artifact.verified ? '当前一致' : '留档已核验'}</span></li>)}</ul>
        : <p>{!session ? '选中会话后可核验输出' : outputs ? '当前会话暂无核验通过的输出' : '正在核验留档字节…'}</p>}
      {!!outputs?.unavailable && <p>{outputs.unavailable} 项留档完整性核验未通过</p>}
    </section>
    <section className="right-card">
      <h2><MessageSquare size={16} aria-hidden /> 侧边聊天</h2>
      <button className="text-button" onClick={() => onOpen({ kind: 'chat', label: '侧边聊天' })}>
        {sideSession ? '继续独立副会话' : '开启独立副会话'}
      </button>
    </section>
    <section className="right-card">
      <h2><ShieldCheck size={16} aria-hidden /> 子智能体与验收 <span className="chip muted">{fresh.length + fixed.length}</span></h2>
      <p>Fresh Verifier / {last ? labels[String(last.payload.verdict)] ?? String(last.payload.verdict)
        : conversation.turnRunning ? '回合进行中' : '暂无验收回执'}</p>
      <p>固定检查 / {session?.taskContract ? `${session.taskContract.checked}/${session.taskContract.total}` : `${fixed.length} 条回执`}</p>
      {session && <button className="text-button" onClick={() => onOpen({ kind: 'receipts', label: '终端与回执' })}>查看执行证据</button>}
    </section>
    <section className="right-card">
      <h2><BookOpen size={16} aria-hidden /> 来源
        <button className="icon-button right-source-add" aria-label="添加只读来源" onClick={() => navigate('settings', 'sources')}><Plus size={16} /></button>
      </h2>
      <p className="right-path" title={workspace.path}>{workspace.path.split(/[\\/]/).filter(Boolean).slice(-2).join('/')}</p>
      <ul className="right-rows">{sources.map(source => <li key={source.id}><span title={source.path}>{source.name}</span>
        <span className="chip muted">{source.kind === 'skills' ? 'Skill' : '只读知识'}</span></li>)}</ul>
      {vaultRules.map(rule => <details className="right-vault-rule" key={rule.id}>
        <summary>Vault 规则 / {rule.title}{rule.status === 'confirmed' ? '' : ' / 待审'}</summary><p>{rule.summary}</p>
      </details>)}
      <button className="text-button" onClick={() => onOpen({ kind: 'files', label: 'AGENTS.md', value: 'AGENTS.md' })}>工作区 AGENTS.md</button>
    </section>
    {error && <p className="right-loading" role="status">{error}</p>}
  </div>;
}
