import { useMemo } from 'react';
import { AlertCircle, BookOpen, Check, Trash2 } from 'lucide-react';
import './memory-receipt.css';

const categories: Record<string, string> = {
  constraint: '约束', pitfall: '避坑', decision: '决策', preference: '偏好', fact: '事实',
};

export default function MemoryReceipt({ command, text }: { command: 'remember' | 'forget' | 'memory'; text: string }) {
  const receipt = useMemo<Record<string, unknown> | null>(() => {
    try {
      const parsed: unknown = JSON.parse(text);
      if (parsed === null || typeof parsed !== 'object' || Array.isArray(parsed)) return null;
      return parsed as Record<string, unknown>;
    } catch {
      return null;
    }
  }, [text]);

  if (!receipt) return <p>{text}</p>;

  const ambiguous = receipt.status === 'ambiguous';
  const headings = {
    remember: '已保存记忆',
    forget: ambiguous ? '匹配到多条记忆' : '已遗忘记忆',
    memory: '会话记忆状态',
  };
  const scope = receipt.scope === 'global' ? '全局' : receipt.scope === 'workspace' ? '工作区' : '';
  const category = typeof receipt.category === 'string' ? categories[receipt.category] : undefined;
  const id = typeof receipt.memoryId === 'string' ? receipt.memoryId : undefined;
  const snapshot = receipt.snapshot && typeof receipt.snapshot === 'object'
    ? receipt.snapshot as Record<string, unknown>
    : null;
  const tags = [scope, category].filter(Boolean);

  const Icon = command === 'remember' ? Check
    : command === 'forget' ? (ambiguous ? AlertCircle : Trash2)
      : BookOpen;

  let bodyText: string;
  if (command === 'remember') {
    bodyText = (typeof receipt.summary === 'string' && receipt.summary.trim())
      || (typeof receipt.title === 'string' && receipt.title.trim())
      || (typeof receipt.content === 'string' && receipt.content.trim())
      || '已写入记忆库。';
  } else if (command === 'forget') {
    bodyText = ambiguous
      ? '匹配到多条相近条目，请指定准确 ID 后再执行 /forget。'
      : (typeof receipt.message === 'string' && receipt.message.trim()) || '已从后续记忆检索中移除。';
  } else {
    const snapText = snapshot && typeof snapshot.epoch === 'number'
      ? `纪元 ${snapshot.epoch}，已载入 ${snapshot.tokenCount ?? 0} / ${snapshot.budgetTokens ?? 0} Token`
      : '当前会话尚无冻结快照';
    bodyText = `${snapText}${typeof receipt.pendingCount === 'number' && receipt.pendingCount > 0 ? `，待审 ${receipt.pendingCount} 条` : ''}`;
  }

  const candidateIds = ambiguous && Array.isArray(receipt.candidateIds)
    ? receipt.candidateIds.filter((value: unknown): value is string => typeof value === 'string')
    : [];

  return (
    <section className={`memory-receipt kind-${command}${ambiguous ? ' ambiguous' : ''}`} aria-label={headings[command]}>
      <div className="memory-receipt-main">
        <span className="memory-receipt-icon" aria-hidden><Icon size={14} /></span>
        <div className="memory-receipt-copy">
          <div className="memory-receipt-head">
            <strong>{headings[command]}</strong>
            {tags.map((tag) => <span key={tag} className="memory-receipt-tag">{tag}</span>)}
          </div>
          <p className="memory-receipt-text">{bodyText}</p>
        </div>
      </div>

      {candidateIds.length > 0 && (
        <ul className="memory-receipt-candidates">
          {candidateIds.map((candidate) => <li key={candidate}><code>{candidate}</code></li>)}
        </ul>
      )}

      <details className="memory-receipt-details">
        <summary>审计详情</summary>
        {id && <div className="memory-receipt-id">条目 ID：<code>{id}</code></div>}
        <pre>{JSON.stringify(receipt, null, 2)}</pre>
      </details>
    </section>
  );
}
