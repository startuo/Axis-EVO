import { lazy, Suspense, useState } from 'react';
import { Plus, X } from 'lucide-react';
import { FilesTab } from './FilesTab';
import { TaskDetail } from './TaskDetail';
import { SideConversation } from './SideConversation';
import { CanvasStart } from './CanvasStart';
import { CanvasArtifact } from './CanvasArtifact';
import type { CanvasTab, PanelTarget, RightContext } from './rightWorkbenchTypes';

const ConstellationGraph = lazy(() => import('../../components/ConstellationGraph'));

export default function RightTabCanvas(context: RightContext & {
  tabs: CanvasTab[]; selected: CanvasTab; onActive: (id: number) => void;
  onCloseTab: (id: number) => void; onNewTab: () => void;
  onOpen: (target: PanelTarget, replace?: boolean) => void;
}) {
  const { workspace, session, task, conversation, tabs, selected, onActive, onCloseTab, onNewTab, onOpen } = context;
  const [openedPath, setOpenedPath] = useState('');
  return <div className="right-canvas">
    <div className="right-tabs">
      <div className="right-tab-strip" role="tablist" aria-label="工作画布标签">
        {tabs.map(tab => <div className="right-tab" key={tab.id} data-active={tab.id === selected.id}>
          <button type="button" role="tab" aria-selected={tab.id === selected.id}
            title={tab.label} onClick={() => onActive(tab.id)}>{tab.label}</button>
          <button type="button" aria-label={`关闭标签 ${tab.label}`} className="right-tab-close"
            onClick={() => onCloseTab(tab.id)}><X size={14} /></button>
        </div>)}
      </div>
      <button type="button" className="icon-button" aria-label="新标签页" title="新标签页" onClick={onNewTab}><Plus size={17} /></button>
    </div>
    <div className={`right-tab-body right-tab-${selected.kind}`} role="tabpanel" aria-label={selected.label} key={selected.id}>
      {selected.kind === 'start' && <CanvasStart workspaceId={workspace.id} onOpen={target => onOpen(target, true)} />}
      {selected.kind === 'chat' && <SideConversation {...context} />}
      {selected.kind === 'receipts' && <TaskDetail task={task} session={session} compactHeader={Boolean(session)}
        workspaces={context.workspaces} conversation={conversation} openEvidenceAt={1}
        onOpenInChat={context.onOpenSession} onBack={() => onNewTab()} />}
      {selected.kind === 'files' && <FilesTab workspaceId={workspace.id} workspacePath={workspace.path}
        sessionId={session?.id} requestedFile={selected.value ? { path: selected.value, serial: selected.id } : undefined} />}
      {selected.kind === 'artifact' && selected.value && <CanvasArtifact artifactId={selected.value}
        onLocate={path => { setOpenedPath(path); onOpen({ kind: 'files', label: path.split('/').at(-1) ?? path, value: path }); }} />}
      {selected.kind === 'graph' && <div className="right-canvas-graph">
        <Suspense fallback={<p role="status">正在打开星光图谱…</p>}>
          <ConstellationGraph workspaceId={workspace.id} conversationId={session?.id} initialNode={selected.value} compact />
        </Suspense>
      </div>}
      {selected.kind === 'files' && openedPath && <span className="sr-only" role="status">已定位 {openedPath}</span>}
    </div>
  </div>;
}
