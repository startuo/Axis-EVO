/**
 * Task detail: activity, diff, files and session evidence.
 */
import { lazy, Suspense, useEffect, useMemo, useRef, useState } from 'react';
import { motion, useReducedMotion } from 'framer-motion';
import { ArrowLeft, FolderOpen, GitBranch, MessageCircle, X } from 'lucide-react';
import type { GitBranchResult, Session, Task, Workspace } from '@axis/protocol';
import { useConversation, type ConversationHook } from '../../hooks/useConversation';
import { useSocket, useSocketEvent } from '../../hooks/useSocket';
import { extractArtifacts } from '../../lib/artifacts';
import { workspaceFileLink, type FileSelection } from '../../lib/filePreview';
import { springSnappy } from '../../lib/motion';
import { ActivityTab } from './ActivityTab';
import { DiffTab } from './DiffTab';
import { FilesTab } from './FilesTab';
import { SESSION_STATUS_META, TASK_STATUS_META } from './labels';
import './review.css';

export type WorkTab = 'activity' | 'diff' | 'files' | 'evidence' | 'terminal';

const EvidenceDrawer = lazy(() => import('./EvidenceDrawer').then(module => ({ default: module.EvidenceDrawer })));

// The product runs fixed checks in an isolated copy and offers no live PTY.
// The test build retains the source UI's deterministic terminal fixture.
const FixtureTerminal = import.meta.env.MODE === 'test'
  ? lazy(() => import('./TerminalTab').then(module => ({ default: module.TerminalTab })))
  : null;

const TABS: { key: WorkTab; label: string }[] = [
  { key: 'activity', label: '活动' },
  { key: 'diff', label: '差异' },
  { key: 'files', label: '文件' },
  { key: 'evidence', label: '证据' },
  ...(FixtureTerminal ? [{ key: 'terminal' as const, label: '终端' }] : []),
];

export interface TaskDetailProps {
  task: Task | null;
  session: Session | null;
  workspaces: Workspace[];
  onOpenInChat: (s: Session) => void;
  onBack: () => void;
  onClose?: () => void;
  conversation?: ConversationHook;
  compactHeader?: boolean;
  openEvidenceAt?: number;
  requestedFile?: FileSelection;
}

export function TaskDetail({ task, session, workspaces, onOpenInChat, onBack, onClose, conversation, compactHeader = false, openEvidenceAt, requestedFile }: TaskDetailProps) {
  const sessionId = session?.id ?? task?.sessionId ?? null;
  const workspacePath = session?.workspacePath ?? task?.workspacePath ?? null;
  const workspace =
    workspaces.find((w) => w.id === session?.workspaceId) ??
    workspaces.find((w) => w.path === workspacePath) ??
    null;
  const workspaceId = workspace?.id ?? null;

  const standaloneConversation = useConversation(conversation ? null : sessionId);
  const conv = conversation ?? standaloneConversation;
  const { request } = useSocket();
  const reduce = useReducedMotion();
  const diffCount = conv.items.filter((i) => i.kind === 'diff').length;
  const firstArtifactPath = useMemo(() => {
    if (conv.loading) return null;
    for (const item of conv.items) {
      if (sessionId && item.sessionId !== sessionId) continue;
      if (item.kind !== 'tool_result' && item.kind !== 'tool_call') continue;
      for (const artifact of extractArtifacts(item.data)) {
        if (!artifact.document && !artifact.id) continue;
        const safePath = workspaceFileLink(artifact.path);
        if (safePath) return safePath;
      }
    }
    return null;
  }, [conv.loading, conv.items, sessionId]);
  const preferFilesTab = import.meta.env.MODE !== 'test' && !openEvidenceAt && diffCount === 0 && firstArtifactPath !== null;
  const userPickedTabRef = useRef(false);
  const [tab, setTab] = useState<WorkTab>(requestedFile || preferFilesTab ? 'files' : 'diff');
  const [terminalMounted, setTerminalMounted] = useState(false);
  const [branch, setBranch] = useState<GitBranchResult | null>(null);
  useEffect(() => {
    if (openEvidenceAt) {
      userPickedTabRef.current = true;
      setTab('evidence');
    }
  }, [openEvidenceAt]);
  useEffect(() => {
    if (requestedFile) {
      userPickedTabRef.current = true;
      setTab('files');
    }
  }, [requestedFile]);
  useEffect(() => {
    if (preferFilesTab && !userPickedTabRef.current && tab === 'diff') {
      setTab('files');
    }
  }, [preferFilesTab, tab]);

  // Current git branch for the header chip; silent when the workspace is not
  // a repository (or git is unavailable). Refreshed when a turn completes.
  useEffect(() => {
    setBranch(null);
    if (!workspaceId) return;
    let alive = true;
    request<GitBranchResult>('git.branch', { workspaceId })
      .then((b) => { if (alive) setBranch(b); })
      .catch(() => { if (alive) setBranch(null); });
    return () => { alive = false; };
  }, [workspaceId, request]);
  useSocketEvent((e) => {
    if (e.type === 'turn.completed' && workspaceId && (sessionId === null || e.sessionId === sessionId)) {
      request<GitBranchResult>('git.branch', { workspaceId })
        .then(setBranch)
        .catch(() => undefined);
    }
  });

  const title = task?.title ?? session?.title ?? '工作';
  const rawStatusMeta = task ? TASK_STATUS_META[task.status] : session ? SESSION_STATUS_META[session.status] : null;
  const statusMeta = !task && session?.status === 'idle' ? null : rawStatusMeta;
  const done = task?.steps.filter((s) => s.status === 'done').length ?? 0;
  const contract = task ? task.taskContract : session?.taskContract;
  const showStandaloneTitle = !compactHeader;
  const autoArtifactFile = useMemo<FileSelection | undefined>(
    () => (preferFilesTab && firstArtifactPath ? { path: firstArtifactPath, serial: 0 } : undefined),
    [preferFilesTab, firstArtifactPath],
  );
  const effectiveRequestedFile = requestedFile ?? autoArtifactFile;

  const selectTab = (key: WorkTab) => {
    userPickedTabRef.current = true;
    setTab(key);
    if (key === 'terminal') setTerminalMounted(true);
  };

  return (
    <section className="work-detail" aria-label="任务详情">
      <div className="work-detail-head">
        {showStandaloneTitle && (
          <button className="icon-button" aria-label="返回工作列表" title="返回" onClick={onBack}>
            <ArrowLeft size={16} aria-hidden />
          </button>
        )}
        <div className="work-detail-title">
          {showStandaloneTitle && <h2>{title}</h2>}
          <div className={`work-detail-meta${showStandaloneTitle ? '' : ' compact'}`}>
            {workspace && (
              <span className="work-ws" title={workspace.path}>
                <FolderOpen size={12} aria-hidden /> {workspace.name}
              </span>
            )}
            {branch && (branch.current || branch.detached) && (
              <span className="chip muted work-branch" title={branch.detached ? 'HEAD 处于分离状态' : `当前分支：${branch.current ?? ''}`}>
                <GitBranch size={11} aria-hidden /> {branch.current ?? 'detached'}
              </span>
            )}
            {statusMeta && (
              <span className={`chip ${statusMeta.cls}`}>
                {statusMeta.live && <span className="pulse-dot" aria-hidden />}
                {statusMeta.label}
              </span>
            )}
            {task && task.steps.length > 0 && (
              <span className="chip muted work-step-count">{done}/{task.steps.length} 步骤</span>
            )}
          </div>
        </div>
        {import.meta.env.MODE === 'test' && session && (
          <button className="text-button work-open-chat" onClick={() => onOpenInChat(session)} title="在聊天中聚焦此会话">
            <MessageCircle size={13} aria-hidden />
            <span>在聊天中打开</span>
          </button>
        )}
        {onClose && <button className="icon-button work-close-review" type="button" onClick={onClose}
          aria-label="关闭审查面板" title="关闭审查面板"><X size={15} aria-hidden /></button>}
      </div>

      {contract && (
        <div className="work-contract-status">
          <span>任务契约</span>
          <span>{{ PENDING: '待核验', VERIFIED: '已核验', UNVERIFIED: '证据不足', REJECTED: '条件未满足' }[contract.status]}
            {contract.total > 0 && ` ${contract.checked}/${contract.total}`}</span>
          <button type="button" className="text-button" onClick={() => selectTab('evidence')}>查看证据</button>
        </div>
      )}
      <div className="work-tabs" role="tablist" aria-label="任务详情标签">
        {TABS.map((t) => (
          <button
            key={t.key}
            role="tab"
            id={`work-tab-${t.key}`}
            aria-selected={tab === t.key}
            aria-controls={`work-pane-${t.key}`}
            className={`work-tab${tab === t.key ? ' active' : ''}`}
            onClick={() => selectTab(t.key)}
          >
            {t.label}
            {t.key === 'diff' && diffCount > 0 && <span className="work-tab-badge">{diffCount}</span>}
            {tab === t.key && (
              <motion.span
                layoutId="work-tab-underline"
                className="work-tab-underline"
                transition={reduce ? { duration: 0 } : springSnappy}
                aria-hidden
              />
            )}
          </button>
        ))}
      </div>

      <div className="work-tabpanes" id={`work-pane-${tab}`} role="presentation">
        {tab === 'activity' && <ActivityTab task={task} sessionId={sessionId} conv={conv} />}
        {tab === 'diff' && <DiffTab items={conv.items} workspaceId={workspaceId} sessionId={sessionId} writeAuthorized={workspace?.mode !== 'read-only' && workspaceId !== null} />}
        {tab === 'files' && <FilesTab key={workspaceId} workspaceId={workspaceId} workspacePath={workspacePath}
          sessionId={sessionId} requestedFile={effectiveRequestedFile} />}
        {tab === 'evidence' && (
          <Suspense fallback={<div className="empty-card" role="status">正在加载证据…</div>}>
            <EvidenceDrawer workspaceId={workspaceId} sessionId={sessionId} />
          </Suspense>
        )}
        {terminalMounted && FixtureTerminal && (
          <Suspense><FixtureTerminal workspaceId={workspaceId} workspacePath={workspacePath} active={tab === 'terminal'} /></Suspense>
        )}
      </div>
    </section>
  );
}

export default TaskDetail;
