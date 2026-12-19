/** Skill 进化策略：off / observe / auto，调用 skills-mcp 的 skill.setPolicy。 */
import { useEffect, useState } from 'react';
import { LoaderCircle, Sparkles } from 'lucide-react';
import type { Settings, Workspace } from '@axis/protocol';
import { useToast } from '../../../components/Toasts';
import { errorMessage } from '../../../lib/format';
import type { useSocket } from '../../../hooks/useSocket';
import { EmptyHint, Field, SectionHeader, Select } from '../ui';

type Policy = Settings['evolutionPolicy'];

const OPTIONS: { value: Policy; title: string; desc: string }[] = [
  { value: 'off', title: '关闭', desc: '不记录使用反馈，也不生成候选技能。技能库保持静态。' },
  { value: 'observe', title: '观察', desc: '记录反馈并生成候选版本，但必须经人工审核确认后才会采纳。推荐默认。' },
  { value: 'auto', title: '自动', desc: '符合动作条件且通过固定检查的候选可自动采纳。改写技能需要绑定修订模型。' },
];

export interface EvolutionSectionProps {
  settings: Settings | null;
  refreshSettings: () => Promise<Settings>;
  request: ReturnType<typeof useSocket>['request'];
  pythonWorkspaces?: Workspace[];
}

export function EvolutionSection({ settings, refreshSettings, request, pythonWorkspaces }: EvolutionSectionProps) {
  const toast = useToast();
  const [pending, setPending] = useState<Policy | null>(null);
  const [workspaceId, setWorkspaceId] = useState('');
  const workspace = pythonWorkspaces?.find((item) => item.id === workspaceId) ?? pythonWorkspaces?.[0];
  const current = (pythonWorkspaces ? workspace?.evolutionPolicy : settings?.evolutionPolicy) ?? 'observe';

  const choose = async (policy: Policy) => {
    if (policy === current || pending || (pythonWorkspaces && !workspace)) return;
    setPending(policy);
    try {
      await request('skill.setPolicy', { policy, ...(workspace ? { workspaceId: workspace.id } : {}) });
      if (!pythonWorkspaces) await refreshSettings();
      toast.push('success', '进化策略已更新');
    } catch (e) {
      toast.push('error', `更新失败：${errorMessage(e)}`);
    } finally {
      setPending(null);
    }
  };

  return (
    <section className="set-section" aria-label="Skill 进化策略">
      <SectionHeader icon={Sparkles} title="Skill 进化策略" description={pythonWorkspaces
        ? '为所选工作区设置技能演进策略。候选采纳受该工作区的评估规则约束。'
        : '控制技能如何根据使用反馈自我演进。策略与技能库视图共享同一设置，实时同步。'} />
      {pythonWorkspaces && (workspace ? (
        <div className="set-card">
          <Field label="策略工作区">
            <Select aria-label="策略工作区" value={workspace.id} onChange={(event) => setWorkspaceId(event.target.value)}
              disabled={pending !== null}>
              {pythonWorkspaces.map((item) => <option key={item.id} value={item.id}>{item.name}</option>)}
            </Select>
          </Field>
        </div>
      ) : <EmptyHint>请先授权工作区。</EmptyHint>)}
      {(!pythonWorkspaces || workspace) && <div className="set-policy-grid" role="radiogroup" aria-label="进化策略">
        {OPTIONS.map((opt) => {
          const selected = current === opt.value;
          const isPending = pending === opt.value;
          return (
            <button
              key={opt.value}
              role="radio"
              aria-checked={selected}
              className={`set-policy-card${selected ? ' selected' : ''}`}
              onClick={() => void choose(opt.value)}
              disabled={pending !== null}
            >
              <span className="set-policy-title">
                {opt.title}
                {isPending && <LoaderCircle size={13} className="spin" aria-hidden />}
                {selected && !isPending && <span className="set-policy-check" aria-hidden>✓</span>}
              </span>
              <span className="set-policy-desc">{opt.desc}</span>
            </button>
          );
        })}
      </div>}
      {current === 'auto' && workspace?.revisionProfileBound === false && <p role="status" className="set-policy-desc">
        AUTO 尚未绑定修订模型。请在工作区演化策略中绑定修订模型及版本，否则需要改写的候选将停在观察阶段。
      </p>}
      {pythonWorkspaces && <CodexMode request={request} />}
    </section>
  );
}

const CONNECT_MODES = [
  ['AUDIT_ONLY', '只读体检', '检查目录、版本与会话信号，保留人工决策。'],
  ['STRICT_GATE', '严格门控', '只接收待审提案。不会自动应用或改写文件。'],
  ['EVOLVE_SKILL', '受控隔离演化', '需配置预算并通过 CLI 审批执行。候选通过对照后仍需单独确认采用。'],
  ['META_RSI', '元策略自适应', '跨轮自适应选策。连续 3 次真实退步自动降级，保留内置兜底。晋升须经 CLI 元留出评测与人工 SHA-256 摘要审批。不在后台自动运行。'],
];

function CodexMode({ request }: Pick<EvolutionSectionProps, 'request'>) {
  const [mode, setMode] = useState('');
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState('');
  useEffect(() => {
    let active = true;
    void request<{ mode: string }>('codex.mode').then(value => {
      if (active) setMode(value.mode);
    }).catch(() => { if (active) setError('无法读取 Codex 策略，请检查本地账本。'); });
    return () => { active = false; };
  }, [request]);
  async function choose(value: string) {
    setBusy(true);
    setError('');
    try {
      const updated = await request<{ mode: string }>('codex.setMode', { mode: value });
      setMode(updated.mode);
    } catch {
      setError('保存失败，请核对本地账本后重试。');
    } finally {
      setBusy(false);
    }
  }
  return <div className="set-card">
    <strong>Codex 技能策略</strong>
    <p className="set-policy-desc">切换档位只保存本机设置。关闭和观察对应只读体检，自动对应严格门控。两套设置独立生效。</p>
    <div className="set-policy-grid cx-modes" role="group" aria-label="Codex 技能策略">
      {CONNECT_MODES.map(([id, label, description]) => <button key={id} type="button"
        className={'set-policy-card' + (id === mode ? ' selected' : '')} aria-pressed={id === mode}
        disabled={!mode || busy} onClick={() => void choose(id)}>
        <span className="set-policy-title">{label}{id === mode && <span className="set-policy-check">✓</span>}</span>
        <code>{id}</code>
        <span className="set-policy-desc">{description}</span>
      </button>)}
    </div>
    {error && <p role="alert">{error}</p>}
  </div>;
}
