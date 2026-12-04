import { useEffect, useRef, useState } from 'react';
import { X } from 'lucide-react';
import { ConfirmButton } from '../../components/ConfirmButton';
import { useSocket } from '../../hooks/useSocket';
import './instructionsEditor.css';

type Instructions = { content: string; sha256: string | null; exists: boolean; suggestedTokens: number };
const MAX_BYTES = 32 * 1024;

function InstructionsPane({ workspaceId, active }: { workspaceId?: string; active: boolean }) {
  const { request } = useSocket();
  const [saved, setSaved] = useState<Instructions>();
  const [draft, setDraft] = useState('');
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState('');
  const [notice, setNotice] = useState('');
  const [loadAttempt, setLoadAttempt] = useState(0);
  const bytes = new TextEncoder().encode(draft).byteLength;
  const tokens = draft.match(/[A-Za-z0-9_]+|[^\sA-Za-z0-9_]/gu)?.length ?? 0;

  useEffect(() => {
    let current = true;
    void request<Instructions>('instructions.read', { workspaceId }).then(value => {
      if (!current) return;
      setSaved(value);
      setDraft(value.content);
    }, reason => {
      if (current) setError(reason instanceof Error ? reason.message : String(reason));
    });
    return () => { current = false; };
  }, [loadAttempt, request, workspaceId]);

  async function save() {
    if (!saved) return;
    setBusy(true);
    setError('');
    setNotice('');
    try {
      const value = await request<Instructions>('instructions.save', { workspaceId, content: draft, expectedSha256: saved.sha256 });
      setSaved(value);
      setDraft(value.content);
      setNotice('规范已保存，新会话将使用此版本。');
    } catch (reason) {
      setError(reason instanceof Error ? reason.message : String(reason));
    } finally { setBusy(false); }
  }

  return <div role="tabpanel" hidden={!active} id={workspaceId ? 'instruction-project' : 'instruction-global'}
    aria-label={workspaceId ? '当前工作区规范' : '全局规范'}>
    {error && <p role="alert">{error}</p>}
    {!saved && (error ? <button type="button" className="button" onClick={() => {
      setError(''); setLoadAttempt(attempt => attempt + 1);
    }}>重新读取</button> : <p role="status">正在读取规范…</p>)}
    {saved && <>
      <label className="instructions-draft">
        <span>AGENTS.md {saved.exists ? '' : '（尚未创建）'}</span>
        <textarea spellCheck={false} value={draft} disabled={busy} onChange={event => {
          setDraft(event.target.value); setNotice('');
        }} />
      </label>
      <div className="instructions-stats">
        <span>{bytes.toLocaleString()} / {MAX_BYTES.toLocaleString()} 字节</span>
        <span>{tokens.toLocaleString()} 词法 Token</span>
        {tokens > saved.suggestedTokens && <span className="chip warn">已超建议预算 {saved.suggestedTokens}</span>}
        {bytes > MAX_BYTES && <span role="alert">超出 32 KiB 上限</span>}
      </div>
      <div className="instructions-save">
        {notice && <span role="status">{notice}</span>}
        <ConfirmButton label="保存规范" confirmLabel="确认保存" className="button primary"
          disabled={busy || draft === saved.content || bytes > MAX_BYTES} onConfirm={() => void save()}>
          {busy ? '保存中…' : '保存规范'}
        </ConfirmButton>
      </div>
    </>}
  </div>;
}

export default function InstructionsEditor({ workspaceId, workspaceName, onClose }: {
  workspaceId?: string; workspaceName?: string; onClose: () => void;
}) {
  const ref = useRef<HTMLDialogElement>(null);
  const [scope, setScope] = useState<'global' | 'project'>('global');
  useEffect(() => {
    const dialog = ref.current;
    dialog?.showModal();
    return () => dialog?.close();
  }, []);
  return <dialog className="instructions-dialog" ref={ref} aria-labelledby="instructions-title"
    onCancel={event => { event.preventDefault(); onClose(); }}
    onKeyDown={event => { if (event.key === 'Escape') event.stopPropagation(); }}>
    <header>
      <div><h2 id="instructions-title">协作规范 AGENTS.md</h2>
        <p>保存后将在新会话生效，当前会话沿用已冻结的规范与缓存。</p></div>
      <button type="button" className="icon-button" aria-label="关闭协作规范" onClick={onClose}><X size={17} /></button>
    </header>
    <div className="instructions-scopes" role="tablist" aria-label="规范范围">
      <button type="button" className="button" role="tab" aria-selected={scope==='global'}
        aria-controls="instruction-global" onClick={() => setScope('global')}>全局规范</button>
      <button type="button" className="button" role="tab" aria-selected={scope==='project'} disabled={!workspaceId}
        aria-controls={workspaceId ? 'instruction-project' : undefined} onClick={() => setScope('project')}>当前工作区规范</button>
    </div>
    {scope==='project' && <p className="instructions-workspace">{workspaceName}</p>}
    <InstructionsPane active={scope==='global'} />
    {workspaceId && <InstructionsPane key={workspaceId} workspaceId={workspaceId} active={scope==='project'} />}
  </dialog>;
}
