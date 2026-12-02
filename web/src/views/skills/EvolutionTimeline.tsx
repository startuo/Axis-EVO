/**
 * Evolution timeline (skills-mcp stream): conclusion-first human cards with
 * full host-recomputed A/B verification and SHA-256 audit tucked into an
 * expandable details panel.
 */
import { useState } from 'react';
import { AlertTriangle, Check, ChevronRight, FlaskConical, GitBranch, X } from 'lucide-react';
import type { SkillEvolution } from '@axis/protocol';
import type { EvolutionEvidenceSummary, ProductEvolutionCycle } from './types';

export interface EvolutionTimelineProps {
  evolutions: SkillEvolution[];
  evidence: Record<string, EvolutionEvidenceSummary>;
  cycles?: ProductEvolutionCycle[];
  onArchive?: (cycleId: string) => Promise<boolean | void> | void;
}

const STATUS_LABEL: Record<SkillEvolution['status'], { text: string; chip: string }> = {
  proposed: { text: '已提案', chip: 'info' },
  evaluating: { text: 'A/B 评估中', chip: 'info' },
  observing: { text: '观察中', chip: 'warn' },
  adopted: { text: '已采用', chip: 'success' },
  rejected: { text: '已拒绝', chip: 'danger' },
  stopped: { text: '已停止', chip: 'muted' },
};

function formatTime(iso: string): string {
  const d = new Date(iso);
  return Number.isNaN(d.getTime()) ? iso : d.toLocaleString();
}

export function EvolutionTimeline({ evolutions, evidence, cycles = [], onArchive }: EvolutionTimelineProps) {
  if (cycles.length > 0) {
    return <div className="sk-timeline" data-testid="evolution-timeline">
      {[...cycles].reverse().map(cycle => <ProductCycle key={cycle.id} cycle={cycle} onArchive={onArchive} />)}
    </div>;
  }
  if (evolutions.length === 0) {
    return (
      <div className="sk-empty compact">
        <FlaskConical size={20} strokeWidth={1.5} aria-hidden />
        <div className="sk-empty-title">还没有进化周期</div>
        <div className="sk-empty-desc">对使用过该技能的会话提交反馈后，这里会记录提案、隔离评估与采用决策。</div>
      </div>
    );
  }
  return (
    <div className="sk-timeline" data-testid="evolution-timeline">
      {evolutions.map(cycle => {
        const status = STATUS_LABEL[cycle.status];
        const summary = evidence[cycle.id];
        return (
          <div className={`sk-cycle ${cycle.status}`} key={cycle.id}>
            <div className="sk-cycle-card">
              <div className="sk-cycle-head">
                <span className={`chip ${status.chip}`}>{status.text}</span>
                <span className={`chip ${cycle.rating === 'positive' ? 'success' : 'danger'}`}>
                  {cycle.rating === 'positive' ? '正向反馈' : '负向反馈'}
                </span>
                {cycle.candidateVersion !== undefined && (
                  <span className="chip info"><GitBranch size={11} aria-hidden /> 候选 v{cycle.candidateVersion}</span>
                )}
                <span className="sk-cycle-date">{formatTime(cycle.createdAt)}</span>
              </div>

              {cycle.comment && <div className="sk-cycle-comment">“{cycle.comment}”</div>}

              {summary && summary.checkResults.length > 0 && (
                <div className="sk-cycle-checks">
                  {summary.checkResults.map((r, i) => (
                    <div className="sk-check-row" key={i}>
                      <span className="sk-check-kind">{r.check.kind}</span>
                      <span className="sk-check-value" title={r.check.value}>{r.check.value}</span>
                      <span className={`sk-check-verdict ${r.referencePass ? 'pass' : 'fail'}`}>
                        原版 {r.referencePass ? <Check size={12} aria-hidden /> : <X size={12} aria-hidden />}
                      </span>
                      <span className={`sk-check-verdict ${r.candidatePass ? 'pass' : 'fail'}`}>
                        候选 {r.candidatePass ? <Check size={12} aria-hidden /> : <X size={12} aria-hidden />}
                      </span>
                    </div>
                  ))}
                </div>
              )}

              {cycle.review && (
                <div className="sk-cycle-review">
                  <span className={`chip ${cycle.review.verdict === 'accept' ? 'success' : cycle.review.verdict === 'reject' ? 'danger' : 'muted'}`}>
                    评审 {cycle.review.verdict}
                  </span>
                  <span className="sk-form-note">建议依据独立列出，采用仍由固定检查决定</span>
                </div>
              )}

              {summary?.sourceUsedBrowserMaterial && (
                <div className="sk-disclosure">
                  <AlertTriangle size={13} aria-hidden />
                  原回合使用了浏览器材料且未快照（sourceUsedBrowserMaterial）：评估不重放网页，证据范围受限。
                </div>
              )}

              {cycle.reasons.length > 0 && (
                <details className="sk-audit-details">
                  <summary><ChevronRight size={13} className="sk-audit-chev" aria-hidden />查看验证详情</summary>
                  <div className="sk-audit-body">
                    <ul className="sk-cycle-reasons">
                      {cycle.reasons.map((reason, i) => <li key={i}>{reason}</li>)}
                    </ul>
                    {summary && <div className="sk-hash">evidence sha256 {summary.evidenceSha256.slice(0, 16)}…</div>}
                  </div>
                </details>
              )}
              {cycle.reasons.length === 0 && summary && (
                <details className="sk-audit-details">
                  <summary><ChevronRight size={13} className="sk-audit-chev" aria-hidden />审计校验</summary>
                  <div className="sk-audit-body">
                    <div className="sk-hash">evidence sha256 {summary.evidenceSha256.slice(0, 16)}…</div>
                  </div>
                </details>
              )}
            </div>
          </div>
        );
      })}
    </div>
  );
}

const PRODUCT_OUTCOMES: Record<string, string> = {
  MEASURED: '已执行固定检查', PENDING: '等待实测', NOT_RUN: '未执行固定检查',
  UNCONFIRMED: '测量未确认', RUNNING: '进行中', OBSERVING: '观察中',
  ADOPTED: '已采用', STOPPED: '已停止', UNKNOWN: '结果未确认',
};

const PRODUCT_STATUS_CHIP: Record<string, string> = {
  ADOPTED: 'success', OBSERVING: 'warn', RUNNING: 'info', STOPPED: 'muted', UNKNOWN: 'warn',
};

const ACTION_META: Record<string, { label: string; chip: string; headline: string }> = {
  RETIRE: { label: '建议停用', chip: 'warn', headline: '建议停用此技能' },
  PRUNE: { label: '建议精简', chip: 'info', headline: '建议精简冗余步骤' },
  REVISE: { label: '建议修订', chip: 'info', headline: '建议修订技能指令' },
  KEEP: { label: '保持现状', chip: 'muted', headline: '保持当前版本即可' },
  REJECT: { label: '未采纳', chip: 'danger', headline: '候选版本未通过核验' },
};

const RATIONALE_LABEL: Record<string, string> = {
  DUPLICATE_WORKFLOW_LINES: '工作流存在重复步骤，删减后固定检查结果一致',
  NO_SKILL_BASELINE_EQUAL: '不加载此技能时，同样通过全部固定检查',
  REDUNDANT_SKILL: '技能未带来额外的固定检查增益',
  CONTRACT_GAP: '针对重复出现的验收缺口生成修订方案',
  RETAINED_REGRESSION: '候选版本在历史案例中出现回退，已拦截',
  INSUFFICIENT_EVIDENCE: '当前有效佐证不足，暂保持观察',
};

const TRIAGE_LABEL: Record<string, string> = {
  SYSTEMIC_GAP: '系统性契约缺口', ONE_OFF_CONTEXT: '单次任务上下文',
  STYLE_PREFERENCE: '主观风格偏好', INVARIANT_CONFLICT: '与固定约束冲突',
};

const JUDGE_LABEL: Record<string, string> = {
  CONSISTENT: '两次结论一致', JUDGE_POSITION_INCONSISTENT: '位置交换结论冲突',
  UNCONFIRMED: '结论未确认', NOT_CONFIGURED: '未配置评审模型',
};

function ProductCycle({ cycle, onArchive }: { cycle: ProductEvolutionCycle; onArchive?: (cycleId: string) => Promise<boolean | void> | void }) {
  const [confirmingArchive, setConfirmingArchive] = useState(false);
  const [archiving, setArchiving] = useState(false);
  const { action, triage, tokenChange, rationale, prediction, measuredOutcome: measured, modelAndBenchmark: models } = cycle.simLedger;
  const cases = measured.historicalCases ?? [];
  const checks = [...(measured.checks ?? []), ...(measured.commandChecks ?? [])];
  const noSkill = measured.noSkill;
  const position = measured.positionJudge;
  const actionMeta = action ? ACTION_META[action] : undefined;
  const humanSummary = (rationale && RATIONALE_LABEL[rationale])
    ?? actionMeta?.headline
    ?? PRODUCT_OUTCOMES[measured.status]
    ?? '进化评估记录';

  const highlights: string[] = [];
  if (tokenChange) highlights.push(`指令长度 ${tokenChange.beforeTokens} → ${tokenChange.afterTokens} Token`);
  if (noSkill && noSkill.status !== 'NOT_RUN') {
    highlights.push(`无技能对照 ${noSkill.passed}/${noSkill.total} 通过`);
  }
  if (position && position.status === 'CONSISTENT') {
    highlights.push('盲评结论一致');
  }

  const verdict = (value: boolean, comparable?: boolean) => comparable === false ? '无法比较' : value ? '通过' : '未通过';
  const renderChecks = (rows: typeof checks) => rows.map((check, index) => (
    <div className="sk-check-row" key={index}>
      <span className="sk-check-kind">{check.check?.kind ?? '固定检查'}</span>
      <span className="sk-check-value">{check.name ?? check.check?.value}</span>
      <span className={`sk-check-verdict ${check.referencePassed ? 'pass' : 'fail'}`}>原版 {verdict(check.referencePassed, check.comparable)}</span>
      <span className={`sk-check-verdict ${check.candidatePassed ? 'pass' : 'fail'}`}>候选 {verdict(check.candidatePassed, check.comparable)}</span>
    </div>
  ));

  const handleConfirmArchive = async () => {
    if (!onArchive || archiving) return;
    setArchiving(true);
    try {
      const ok = await onArchive(cycle.id);
      if (ok !== false) setConfirmingArchive(false);
    } finally {
      setArchiving(false);
    }
  };

  return (
    <div className={`sk-cycle ${cycle.status.toLowerCase()}`}>
      <div className="sk-cycle-card">
        <div className="sk-cycle-head">
          <span className={`chip ${PRODUCT_STATUS_CHIP[cycle.status] ?? 'muted'}`}>
            {PRODUCT_OUTCOMES[cycle.status] ?? cycle.status}
          </span>
          {action && (
            <span className={`chip ${actionMeta?.chip ?? 'info'}`}>
              {actionMeta?.label ?? action}
            </span>
          )}
          {cycle.result?.candidate?.version !== undefined && (
            <span className="chip muted">候选 v{cycle.result.candidate.version}</span>
          )}
        </div>

        <p className="sk-cycle-takeaway">{humanSummary}</p>

        {highlights.length > 0 && (
          <div className="sk-cycle-highlights">
            {highlights.map((item) => <span key={item} className="sk-highlight-pill">{item}</span>)}
          </div>
        )}

        {action === 'RETIRE' && noSkill?.retireRecommended && onArchive && (
          confirmingArchive ? (
            <div className="sk-confirm-bar" role="group" aria-label="确认停用技能">
              <AlertTriangle size={14} aria-hidden />
              <span>停用后，后续任务不再调用此技能版本，历史版本与回执仍会保留。</span>
              <div className="sk-confirm-actions">
                <button type="button" className="button" disabled={archiving} onClick={() => setConfirmingArchive(false)}>取消</button>
                <button type="button" className="button sk-danger-confirm" disabled={archiving} onClick={() => void handleConfirmArchive()}>
                  {archiving ? '停用中…' : '确认停用'}
                </button>
              </div>
            </div>
          ) : (
            <div className="sk-cycle-actions">
              <button type="button" className="button" onClick={() => setConfirmingArchive(true)}>停用此技能</button>
            </div>
          )
        )}

        <details className="sk-audit-details">
          <summary><ChevronRight size={13} className="sk-audit-chev" aria-hidden />查看验证与审计详情</summary>
          <div className="sk-audit-body">
            <dl className="sk-sim">
              {triage && <>
                <dt>反馈分诊</dt><dd>{TRIAGE_LABEL[triage.category] ?? triage.category}，{triage.corroborationCount} 个佐证</dd>
                {triage.conflictingRules.length > 0 && <><dt>冲突约束</dt><dd>
                  {triage.conflictingRules.map(({ rule, path }, index) => <span key={index}>{rule}{path && ` / ${path}`}</span>)}
                </dd></>}
              </>}
              {tokenChange && <><dt>指令 Token（本地估计）</dt><dd>{tokenChange.beforeTokens} → {tokenChange.afterTokens} tok</dd></>}
              <dt>编辑理由</dt><dd>{rationale ?? '尚无修订理由'}</dd>
              <dt>测试前预测</dt><dd>{prediction ?? '尚无预测'}</dd>
              <dt>实测结果</dt><dd>{PRODUCT_OUTCOMES[measured.status] ?? measured.status}</dd>
              {noSkill && <>
                <dt>无技能对照</dt><dd>{noSkill.status === 'NOT_RUN' ? '未执行' : `${noSkill.passed}/${noSkill.total} 项固定检查通过`}
                  {noSkill.violations.map((reason, index) => <span key={index}>{reason}</span>)}
                </dd>
              </>}
              {position && <><dt>位置交换盲评</dt><dd>
                {JUDGE_LABEL[position.availability ?? position.status] ?? JUDGE_LABEL[position.status]}
              </dd></>}
              <dt>模型与基准</dt>
              <dd>
                {models.generationModel && <span>生成模型 {models.generationModel.modelId}</span>}
                {models.evaluationModel && <span>评估模型 {models.evaluationModel.modelId}</span>}
                {models.benchmarkRequestSha256 && <span className="sk-hash" title={models.benchmarkRequestSha256}>基准 SHA-256 {models.benchmarkRequestSha256}</span>}
                {!models.generationModel && !models.evaluationModel && !models.benchmarkRequestSha256 && '尚无模型与基准回执'}
              </dd>
            </dl>
            {checks.length > 0 && <section className="sk-cycle-checks" aria-label="固定检查 A/B">{renderChecks(checks)}</section>}
            {measured.reasons && measured.reasons.length > 0 && (
              <ul className="sk-cycle-reasons">{measured.reasons.map(reason => <li key={reason}>{reason}</li>)}</ul>
            )}
            {cases.map(example => (
              <details className="sk-cycle-checks" key={example.experienceId}>
                <summary title={example.experienceId}>历史案例 {example.experienceId.slice(-12)}</summary>
                {renderChecks([...example.checks, ...example.commandChecks])}
                {example.reasons.length > 0 && <ul className="sk-cycle-reasons">{example.reasons.map(reason => <li key={reason}>{reason}</li>)}</ul>}
              </details>
            ))}
          </div>
        </details>
      </div>
    </div>
  );
}

export default EvolutionTimeline;
