import { useEffect, useState, type FormEvent } from 'react';
import { ArrowUp, ArrowUpRight, BookOpen, Check, ChevronDown, CircleCheck, Clock3, FileText, FolderOpen,
  Layers3, ListChecks, Maximize2, Pin, PinOff, ShieldAlert, X } from 'lucide-react';
import type { Session, Workspace } from '@axis/protocol';
import { BrandMark } from '../../components/BrandMark';
import { socket } from '../../lib/socket';
import { initialPreviewQuery, previewKind, type StructuredPreview } from '../../lib/filePreview';
import { Knowledge, Skills, type Source } from './Library';
import './companion.css';

type FileReceipt = { path: string; sizeBytes: number; sha256: string };
type Task = {
  taskId: string; conversationId: string; title: string; status: keyof typeof states;
  createdAt: string; origin: string; clientLabel: string | null; summary: string;
  approval: { id: string; paths: string[]; risk: string; tool: string } | null;
  artifacts: FileReceipt[]; receipt: { code: string | null };
};
type Feed = { tasks: Task[]; sources: Source[] };
type Props = {
  workspaces: Workspace[]; selected: string | null; theme: 'light' | 'dark';
  pinned: boolean; onPin?: () => void; onFull: (session?: Session) => void;
  onWorkspace: (id: string) => void; profileId?: string;
};
const states = { RUNNING: '运行中', AWAITING_APPROVAL: '待审批', COMPLETED: '已完成',
  FAILED: '未完成', CANCELLED: '已取消', HALTED_UNKNOWN: '结果未知' };
const actions: Record<string,string> = { write_document: '写入文档', write_file: '写入文件', patch_file: '修改文件',
  patch_lines: '修改指定行', delete_file: '删除文件', move_file: '移动文件', create_directory: '新建目录' };
const tabs = [['任务与审批', ListChecks], ['Skill 库', Layers3], ['知识与记忆', BookOpen]] as const;

function excerpt(data: StructuredPreview) {
  switch (data.kind) {
    case 'word': return data.blocks.map(b => b.type === 'table' ? b.rows.map(r => r.join(' | ')).join('\n') : b.text).join('\n');
    case 'table': return [data.header, ...data.rows].map(r => r.join(' | ')).join('\n');
    case 'presentation': return data.slides.map(s => [s.title, ...s.points.map(p => p.text)].join('\n')).join('\n');
    case 'pdf': return data.pages.map(p => p.text).join('\n');
    default: return '';
  }
}

function Deliverable({ file, workspaceId }: { file: FileReceipt; workspaceId: string }) {
  const [preview, setPreview] = useState('');
  const [open, setOpen] = useState(false);
  async function expand() {
    setOpen(!open);
    if (open || preview) return;
    const args = { workspaceId, path: file.path };
    try {
      const data = previewKind(file.path) === 'structured'
        ? await socket.request<StructuredPreview>('fs.preview', { ...args, ...initialPreviewQuery(file.path) })
        : await socket.request<{ content: string; sha256: string }>('fs.read', { ...args, maxBytes: 4096 });
      const snippet = 'content' in data ? data.content : excerpt(data);
      setPreview(data.sha256 !== file.sha256 ? '文件版本已变化，请在工作台核对。'
        : snippet.slice(0, 900) || '暂无文字预览，请在工作台查看。');
    } catch { setPreview('无法读取该文件，请检查工作区权限与文件状态。'); }
  }
  return <div>
    <button className="cp-file" aria-expanded={open} onClick={() => void expand()}>
      <FileText size={15}/><span>{file.path}</span><small>{file.sizeBytes.toLocaleString()} B</small><ChevronDown size={14}/>
    </button>
    {open && <div className="cp-preview"><small>内容节选，SHA-256 {file.sha256.slice(0,12)}</small>
      <p>{preview || '读取中…'}</p></div>}
  </div>;
}

function Tasks({ workspaceId, tasks, onFull, profileId, busy, run }: {
  workspaceId: string; tasks: Task[]; onFull: Props['onFull']; profileId?: string; busy: boolean;
  run: (action: () => Promise<void>) => void;
}) {
  const [text, setText] = useState('');
  function send(e: FormEvent) {
    e.preventDefault();
    if (!text.trim() || !profileId || busy) return;
    run(async () => {
      const draft = await socket.request<Session>('session.create', { workspaceId, profileId, title: text.trim().slice(0,80) });
      await socket.request('turn.start', { sessionId: draft.id, profileId, text: text.trim() });
      setText('');
    });
  }
  return <>
    <div className="cp-scroll">
      <div className="cp-heading"><h2>任务动态</h2><small>最近 {tasks.length} 项</small></div>
      {!tasks.length && <p>暂无任务。可在下方输入指令，或由已接入的主智能体委派。</p>}
      {tasks.map(t => {
        const a = t.approval;
        const decide = (decision: string) => run(async () => {
          await socket.request('companion.decide', { workspaceId, taskId: t.taskId, approvalId: a!.id, decision });
        });
        const Status = a ? ShieldAlert : t.status === 'COMPLETED' ? CircleCheck : Clock3;
        return <article key={t.taskId} className={'cp-card cp-' + t.status}>
          <div className="cp-line">
            <span className="cp-status"><Status size={14}/>{states[t.status]}</span>
            {t.origin === 'external_dispatch' && (
              <span className="cp-source">{t.clientLabel ? `外部委派（${t.clientLabel}）` : '外部委派'}</span>
            )}
            <time dateTime={t.createdAt} title={t.createdAt}>{new Date(t.createdAt).toLocaleTimeString('zh-CN', {hour:'2-digit', minute:'2-digit'})}</time>
          </div>
          <button className="cp-link" title="在完整工作台打开对话" onClick={() => run(async () => {
            const { session } = await socket.request<{session: Session}>('session.get', { sessionId: t.conversationId });
            onFull(session);
          })}>{t.title}<ArrowUpRight size={15}/></button>
          {a && <div className="cp-review">
            <strong>{actions[a.tool] ?? a.tool}（{a.risk === 'high' ? '高风险' : '工作区写入'}）</strong>
            <code>{a.paths.join(' → ')}</code>
            <div className="cp-line"><small>仅本次操作</small>
              <button className="button" disabled={busy} onClick={() => decide('reject')}><X size={14}/>拒绝</button>
              <button className="button primary" disabled={busy} onClick={() => decide('approve')}><Check size={14}/>批准</button>
            </div>
          </div>}
          {t.summary && <p>{t.summary}</p>}
          {t.status === 'RUNNING' && <div className="cp-running" aria-label="处理中"/>}
          {t.receipt.code && <small>{t.receipt.code}</small>}
          {t.artifacts.map((file,i) => <Deliverable key={file.sha256 + i} workspaceId={workspaceId} file={file}/>)}
        </article>;
      })}
    </div>
    <form className="cp-compose" onSubmit={send}>
      <input aria-label="快捷指令" value={text} onChange={e => setText(e.target.value)} maxLength={12000}
        disabled={!profileId || busy} placeholder={profileId ? '给这个工作区发一条指令…' : '请先在工作台选择模型'}/>
      <button aria-label="发送任务" className="button primary" disabled={!text.trim() || busy || !profileId}><ArrowUp size={17}/></button>
    </form>
  </>;
}

function WorkspaceContent({ selected: workspaceId, onFull, profileId }: Pick<Props,'onFull'|'profileId'> & { selected: string }) {
  const [tab, setTab] = useState(0);
  const [feed, setFeed] = useState<Feed>();
  const [error, setError] = useState('');
  const [offline, setOffline] = useState(false);
  const [busy, setBusy] = useState(false);
  const [revision, refresh] = useState(0);
  useEffect(() => {
    let active = true;
    let timer: ReturnType<typeof setTimeout>;
    async function poll() {
      try {
        const next = await socket.request<Feed>('companion.read', { workspaceId });
        if (active) { setFeed(next); setOffline(false); }
      } catch { if (active) setOffline(true); }
      if (active) timer = setTimeout(poll, 2500);
    }
    void poll();
    return () => { active = false; clearTimeout(timer); };
  }, [workspaceId, revision]);
  const run = async (action: () => Promise<void>) => {
    setBusy(true);
    setError('');
    try { await action(); }
    catch (e) { setError(e instanceof Error ? e.message : '操作失败，请重新核对。'); }
    finally { setBusy(false); refresh(v => v + 1); }
  };
  const pending = feed?.tasks.filter(t => t.approval).length ?? 0;
  return <>
    <nav className="cp-tabs" aria-label="伴随视图">
      {tabs.map(([title,Icon], index) => <button key={title} aria-pressed={tab===index} onClick={() => setTab(index)}>
        <Icon size={15}/>{title}{index === 0 && pending > 0 && <b>{pending}</b>}
      </button>)}
    </nav>
    {(offline || error) && <div role="alert">{offline ? '任务更新中断，正在重连…' : error}</div>}
    <div className="cp-pane" hidden={tab !== 0}>
      {feed ? <Tasks workspaceId={workspaceId} tasks={feed.tasks} profileId={profileId} onFull={onFull} busy={busy || offline} run={run}/>
        : <p>正在读取任务…</p>}
    </div>
    {tab === 1 && <Skills workspaceId={workspaceId}/>}
    {tab === 2 && <Knowledge workspaceId={workspaceId} sources={feed?.sources}/>}
  </>;
}

export default function Companion(props: Props) {
  const { theme, pinned, onPin, onFull, selected, workspaces, onWorkspace } = props;
  const current = workspaces.find(w => w.id === selected);
  return <section className="companion" aria-label="Axis 伴随侧边栏">
    <header className="cp-bar">
      <BrandMark theme={theme}/>
      {onPin && <button className="icon-button" title={pinned ? '取消置顶' : '窗口置顶'} aria-label="窗口置顶" aria-pressed={pinned} onClick={onPin}>
        {pinned ? <Pin size={16}/> : <PinOff size={16}/>}
      </button>}
      <button className="icon-button" title="返回完整工作台" aria-label="返回完整工作台" onClick={() => onFull()}><Maximize2 size={16}/></button>
    </header>
    {current ? <>
      <label className="cp-workspace">
        <FolderOpen size={17}/><select aria-label="工作区" value={current.id} onChange={e => onWorkspace(e.target.value)}>
          {workspaces.map(w => <option key={w.id} value={w.id}>{w.name}</option>)}
        </select><ChevronDown size={14}/><small>{current.mode === 'read-only' ? '只读' : '可写'}</small>
      </label>
      <WorkspaceContent key={current.id} selected={current.id} profileId={props.profileId} onFull={onFull}/>
    </> : <div className="cp-scroll"><h2>还没有工作区</h2><p>请在完整工作台选择并授权文件夹。</p>
      <button className="button" onClick={() => onFull()}>打开工作台</button></div>}
  </section>;
}
