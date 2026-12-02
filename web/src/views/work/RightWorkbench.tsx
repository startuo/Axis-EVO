import { lazy, Suspense, useEffect, useRef, useState } from 'react';
import { LayoutGrid, Maximize2, Minimize2, PanelsTopLeft, X } from 'lucide-react';
import type { CanvasTab, PanelTarget, RightWorkbenchProps } from './rightWorkbenchTypes';
import './rightWorkbench.css';

const Overview = lazy(() => import('./RightOverviewCard'));
const Canvas = lazy(() => import('./RightTabCanvas'));
const newTab = { kind: 'start', label: '新标签页' } as const;

export default function RightWorkbench({ onClose, full, onFull, requestFile, requestEvidence, ...context }: RightWorkbenchProps) {
  const [mode, setMode] = useState<'overview' | 'canvas'>('overview');
  const serial = useRef(1);
  const [tabs, setTabs] = useState<CanvasTab[]>([{ id: 0, ...newTab }]);
  const [active, setActive] = useState(0);
  const selected = tabs.find(tab => tab.id === active) ?? tabs[0];

  const open = (target: PanelTarget, replace = false) => {
    const existing = tabs.find(tab => target.kind !== 'start' && tab.kind === target.kind && tab.value === target.value);
    const id = existing?.id ?? (replace && selected.kind === 'start' ? selected.id : serial.current++);
    if (!existing) setTabs(current => current.some(tab => tab.id === id)
      ? current.map(tab => tab.id === id ? { ...target, id } : tab)
      : [...current, { ...target, id }]);
    setActive(id);
    setMode('canvas');
  };

  function closeTab(id: number) {
    const index = tabs.findIndex(tab => tab.id === id);
    const next = tabs.filter(tab => tab.id !== id);
    if (next.length === 0) next.push({ id: serial.current++, ...newTab });
    setTabs(next);
    if (id === active) setActive(next[Math.max(0, index - 1)].id);
  }

  // Repeated requests from the center are intentionally keyed by their serial.
  useEffect(() => {
    if (requestFile) open({ kind: 'files', label: requestFile.path.split('/').at(-1) ?? '文件', value: requestFile.path });
  }, [requestFile]);
  useEffect(() => {
    if (requestEvidence) open({ kind: 'receipts', label: '终端与回执' });
  }, [requestEvidence]);

  return <div className="right-workbench">
    <header className="right-toolbar">
      <div className="right-modes" role="group" aria-label="右侧工作台模式">
        <button type="button" aria-pressed={mode === 'overview'} onClick={() => setMode('overview')}><LayoutGrid size={15} /> 概览</button>
        <button type="button" aria-pressed={mode === 'canvas'} onClick={() => setMode('canvas')}><PanelsTopLeft size={15} /> 画布</button>
      </div>
      <button type="button" className="icon-button" aria-label={full ? '退出全屏画布' : '全屏工作台'}
        title={full ? '退出全屏' : '全屏'} onClick={onFull}>{full ? <Minimize2 size={16} /> : <Maximize2 size={16} />}</button>
      <button type="button" className="icon-button" aria-label="收起右侧工作台" title="收起" onClick={onClose}><X size={17} /></button>
    </header>
    <Suspense fallback={<p className="right-loading" role="status">正在打开工作台…</p>}>
      {mode === 'overview'
        ? <Overview {...context} onOpen={open} />
        : <Canvas {...context} tabs={tabs} selected={selected} onActive={setActive}
          onCloseTab={closeTab} onOpen={open} onNewTab={() => open(newTab)} />}
    </Suspense>
  </div>;
}
