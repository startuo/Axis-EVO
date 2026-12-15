import { useEffect, useMemo, useRef, useState } from 'react';
import { Crosshair, GitFork, ListTree, RefreshCw, Sparkles, X } from 'lucide-react';
import { useConstellation } from '../hooks/useConstellation';
import type { Constellation, ConstellationNode } from '../lib/constellation';
import { mountStarCanvas } from './constellationCanvas';
import { ConstellationDetails } from './ConstellationDetails';
import './constellation.css';

const FILTERS = [
  ['all', '全部'], ['evolution', 'Skill 自进化'], ['pitfall', '避坑驱动链'], ['l0', '工作区 L0'], ['health', '仅看臃肿/冲突体检'],
] as const;
type Filter = typeof FILTERS[number][0];

function filterGraph(data: Constellation | undefined, filter: Filter) {
  if (!data) return { nodes: [], edges: [] };
  if (filter === 'all') return data;
  const pitfallNodes = data.nodes.filter(node => node.kind === 'memory' && node.category === 'pitfall');
  const pitfallIds = new Set(pitfallNodes.map(node => node.id));
  const relatedIds = new Set(data.edges.flatMap(edge =>
    edge.kind === 'PITFALL_TRIGGERS_SKILL' ? [edge.target]
      : edge.kind === 'EVIDENCE_BACKS_MEMORY' && pitfallIds.has(edge.target) ? [edge.source] : []));
  const nodes = data.nodes.filter(node => filter === 'evolution'
    ? node.kind !== 'memory' && node.kind !== 'evidence'
    : filter === 'health' ? (node.kind === 'skill' || node.kind === 'skill_discovery') && node.audit
      && (node.kind !== 'skill' || !node.archived) && (node.audit.healthStatus !== 'LEAN' || node.audit.conflict)
    : filter === 'l0' ? node.kind === 'memory' && node.l0
      : pitfallIds.has(node.id) || relatedIds.has(node.id));
  const ids = new Set(nodes.map(node => node.id));
  return { nodes, edges: data.edges.filter(edge => ids.has(edge.source) && ids.has(edge.target)) };
}

export default function ConstellationGraph({ workspaceId, conversationId, initialFilter = 'all', compact = false, initialNode = '' }: {
  workspaceId: string; conversationId?: string | null; initialFilter?: Filter; compact?: boolean; initialNode?: string;
}) {
  const { data, error, reload } = useConstellation(workspaceId, conversationId, false);
  const [filter, setFilter] = useState<Filter>(initialFilter);
  const [picked, setPicked] = useState(initialNode);
  const [reset, setReset] = useState(0);
  const [linkHint, setLinkHint] = useState('');
  const canvas = useRef<HTMLCanvasElement>(null);
  const focus = useRef('');
  const { nodes, edges } = useMemo(() => filterGraph(data, filter), [data, filter]);
  const node = nodes.find(item => item.id === picked);
  focus.current = node?.id ?? '';
  useEffect(() => {
    if (canvas.current && nodes.length) return mountStarCanvas(canvas.current, nodes, edges, setPicked, () => focus.current, setLinkHint);
  }, [nodes, edges, reset]);

  if (error) return <div className="constellation-empty" role="alert">{error} <button className="button" onClick={reload}>重试</button></div>;
  if (!data) return <p className="constellation-empty" role="status">正在读取工作区星图…</p>;
  const stats = data.stats;
  return (
    <section className={`constellation${compact ? ' compact' : ''}`} aria-label="Skill 星光图谱">
      <header className="constellation-heading">
        <div className="constellation-title">
          <Sparkles size={18} aria-hidden />
          <h2>AS-ASE 反迎合减法 Skill 自进化</h2>
        </div>
        <dl className="constellation-metrics">
          <div><dt>误导拦截</dt><dd>{stats.misleadingRejected}</dd></div>
          <div><dt>指令静态精简估算（非运行实测）</dt><dd>{stats.totalTokensSaved.toLocaleString()}</dd></div>
          <div><dt>活跃版本链</dt><dd>{stats.activeSkills}</dd></div>
          <div><dt>重复避坑信号</dt><dd>{stats.pitfallSignals}</dd></div>
        </dl>
      </header>
      <div className="constellation-tools">
        <div className="constellation-filters" role="group" aria-label="星图筛选">
          {FILTERS.map(([id, label]) => <button type="button" key={id} aria-pressed={filter === id}
            onClick={() => { setFilter(id); setPicked(''); }}>{label}</button>)}
        </div>
        <button type="button" className="icon-button" title="重置星图视角" aria-label="重置星图视角"
          onClick={() => setReset(value => value + 1)}><Crosshair size={16} /></button>
        <button type="button" className="icon-button" title="刷新星图" aria-label="刷新星图"
          onClick={reload}><RefreshCw size={16} /></button>
      </div>
      <div className="constellation-body">
        <div className="constellation-field">
          <canvas ref={canvas} className="constellation-canvas" aria-hidden="true" />
          {nodes.length === 0 && <div className="constellation-no-stars">
            <GitFork size={25} aria-hidden />
            <p>{filter === 'all' ? '工作区还没有 Skill 或记忆记录' : '当前筛选下没有星点'}</p>
          </div>}
          {linkHint && <output className="constellation-edge-hint">{linkHint}</output>}
          <div className="constellation-key" aria-hidden="true">
            <span className="gold-line">避坑驱动</span><span className="blue-line">版本演化</span>
            <span className="gray-line">失败回执</span><span className="dashed-line">记忆取代</span>
            <span className="conflict-line">触发冲突</span>
          </div>
        </div>
        {node && (
          <aside className="constellation-inspector" aria-label="星点详情">
            <div className="constellation-detail-title">
              <h3>{node.label}</h3>
              <button type="button" className="icon-button" aria-label="关闭星点详情" onClick={() => setPicked('')}><X size={16} /></button>
            </div>
            <ConstellationDetails key={node.id} node={node} data={data} workspaceId={workspaceId}
              onRefresh={reload} onSelect={(item: ConstellationNode) => {
                if (!nodes.includes(item)) setFilter('all');
                setPicked(item.id);
              }} />
          </aside>
        )}
      </div>
      <label className="constellation-select"><ListTree size={15} aria-hidden /> 定位星点
        <select value={node?.id ?? ''} onChange={event => setPicked(event.target.value)}>
          <option value="">选取节点</option>
          {nodes.map(item => <option key={item.id} value={item.id}>{item.label}</option>)}
        </select>
      </label>
      {data.discoveryTruncated && <p className="constellation-empty">发现范围已达扫描上限，可在技能列表按路径导入其余项目。</p>}
    </section>
  );
}
