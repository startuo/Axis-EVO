import { useState } from 'react';
import { Send } from 'lucide-react';
import { useConversation } from '../../hooks/useConversation';
import { useTurnSender } from '../../hooks/useTurnSender';
import { ThreadTranscript } from './ThreadDialog';
import type { RightContext } from './rightWorkbenchTypes';

export function SideConversation({ workspace, profile, sideSession, onSideSession }: RightContext) {
  const [draft, setDraft] = useState('');
  const side = useConversation(sideSession?.id ?? null);
  const sender = useTurnSender({ sessionId: sideSession?.id ?? null, onSessionCreated: onSideSession,
    addOptimistic: side.addOptimistic, nextSeq: side.nextSeq });

  return <section className="right-chat">
    <header><h2>侧边聊天</h2><p>{workspace.name} / 只读副会话</p></header>
    <div className="right-chat-transcript">
      {sideSession ? <ThreadTranscript items={side.items.filter(item => item.sessionId === sideSession.id)}
        approvals={side.approvals} loading={side.loading} error={side.error} />
        : <p>发送消息后在当前工作区创建副会话。</p>}
    </div>
    <form onSubmit={async event => {
      event.preventDefault();
      const sent = await sender.send(draft, [], {
        mode: workspace.mode, profileId: profile?.id ?? null, workspaceId: workspace.id, sideChat: true,
      });
      if (sent) setDraft('');
    }}>
      <textarea rows={3} aria-label="侧边聊天消息" placeholder={profile ? '输入消息' : '先在设置中配置模型'}
        value={draft} onChange={event => setDraft(event.target.value)} />
      <button className="button primary" disabled={!profile || !draft.trim() || sender.sending || side.turnRunning}>
        <Send size={15} aria-hidden /> 发送
      </button>
    </form>
  </section>;
}
