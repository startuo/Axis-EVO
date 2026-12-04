import { useEffect, useState } from 'react';
import { useSocket } from '../../hooks/useSocket';
import { SKILL_HEALTH_LABEL, type SkillHealthAudit, type OverlapPair } from '../../lib/constellation';
import './skillAuditPanel.css';

type AuditRow = SkillHealthAudit & { id: string; name: string; path: string; archived: boolean };
type Audit = { skills: AuditRow[]; overlapPairs: OverlapPair[]; skippedCount: number; truncated: boolean };

export default function SkillAuditPanel({ workspaceId, onLocate }: { workspaceId: string; onLocate: (id: string) => void }) {
  const { request } = useSocket();
  const [data, setData] = useState<Audit>();
  const [error, setError] = useState('');
  const [filter, setFilter] = useState(false);
  const [version, setVersion] = useState(0);
  const [pairOpen, setPairOpen] = useState(false);
  useEffect(() => {
    let current = true;
    void request<Audit>('skill.audit', { workspaceId }).then(
      result => { if (current) { setData(result); setError(''); } },
      reason => { if (current) setError(reason instanceof Error ? reason.message : String(reason)); },
    );
    return () => { current = false; };
  }, [request, version, workspaceId]);

  const skills = data?.skills ?? [];
  const active = skills.filter(skill => !skill.archived && (skill.healthStatus !== 'LEAN' || skill.conflict));
  const names = new Map(skills.map(skill => [skill.id, skill.name]));
  return <section className="skill-audit" aria-label="Skill 批量健康体检">
    <header><h2>Skill 批量健康体检</h2>
      <button type="button" className="button" onClick={() => setVersion(value => value + 1)}>重新扫描</button>
    </header>
    {error && <p role="alert">{error}</p>}
    {!data && !error && <p role="status">正在扫描工作区与授权 Skill 来源…</p>}
    {data && <>
      <div className="skill-audit-summary">
        <span><strong>{skills.length}</strong> 已体检</span>
        <span><strong>{active.length}</strong> 待复核</span>
        <span><strong>{data.overlapPairs.length}</strong> 重叠对</span>
      </div>
      {(data.truncated || data.skippedCount > 0) && <p>扫描范围受文件与来源上限约束。跳过 {data.skippedCount} 个文件。</p>}
      <label className="skill-audit-filter"><input type="checkbox" checked={filter}
        onChange={event => setFilter(event.target.checked)} /> 仅看臃肿或冲突</label>
      <ul className="skill-audit-list">
        {(filter ? active : skills).map(skill => <li key={skill.id}>
          <div><strong>{skill.name}</strong><small>{skill.path}</small></div>
          <span>{SKILL_HEALTH_LABEL[skill.healthStatus]}{skill.archived ? ' / 已归档' : ''}</span>
          <small>{skill.tokenCount.toLocaleString()} Token / 脚手架 {Math.round(skill.scaffoldingRatio * 100)}%<br />
            {skill.hardRuleCount} 条硬约束 / 每百 Token {skill.hardRuleDensity}</small>
          <button type="button" className="button" aria-label={'在星图定位 ' + skill.name}
            onClick={() => onLocate(skill.id)}>星图定位</button>
        </li>)}
      </ul>
      {data.overlapPairs.length>0 && <details onToggle={event => setPairOpen(event.currentTarget.open)}>
        <summary>触发词重叠对</summary>
        {pairOpen && <ul className="skill-audit-pairs">{data.overlapPairs.slice(0, 100).map(pair =>
          <li key={pair.source + pair.target}>{names.get(pair.source)} ↔ {names.get(pair.target)}
            <small>{Math.round(pair.similarity * 100)}% / {pair.keywords.join('、')}</small></li>)}</ul>}
        {pairOpen && data.overlapPairs.length > 100 && <p>此处显示相似度最高的 100 对。</p>}
      </details>}
    </>}
  </section>;
}
