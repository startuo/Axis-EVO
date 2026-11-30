import './memory-receipt.css';

const categories: Record<string, string> = {
  constraint: '约束', pitfall: '避坑', decision: '决策', preference: '偏好', fact: '事实',
};

export default function MemoryReceipt({ command, text }: { command: 'remember' | 'forget' | 'memory'; text: string }) {
  let receipt;
  try { receipt = JSON.parse(text); } catch { return <p>{text}</p>; }
  if (receipt === null || typeof receipt !== 'object' || Array.isArray(receipt)) return <p>{text}</p>;
  const ambiguous = receipt.status === 'ambiguous';
  const headings = { remember: '已保存记忆', forget: ambiguous ? '匹配到多条记忆' : '已遗忘记忆', memory: '会话记忆状态' };
  const scope = receipt.scope === 'global' ? '全局' : receipt.scope === 'workspace' ? '工作区' : '';
  const category = typeof receipt.category === 'string' ? categories[receipt.category] : undefined;
  const id = typeof receipt.memoryId === 'string' ? receipt.memoryId : undefined;
  const snapshot = receipt.snapshot;

  return (
    <section className="memory-receipt" aria-label={headings[command]}>
      <strong>{headings[command]}</strong>
      {command === 'remember' && typeof receipt.summary === 'string' && <p>{receipt.summary}</p>}
      {command === 'forget' && <p>{ambiguous ? '请用准确的记忆 ID 再执行 /forget。'
        : typeof receipt.message === 'string' ? receipt.message : '该条目已从记忆检索中移除。'}</p>}
      {command === 'memory' && <p>{snapshot && typeof snapshot.epoch === 'number'
        ? `冻结纪元 ${snapshot.epoch}，已用 ${snapshot.tokenCount} / ${snapshot.budgetTokens} Token`
        : '当前会话尚无冻结快照'}{typeof receipt.pendingCount === 'number' ? `，待审 ${receipt.pendingCount} 条` : ''}</p>}
      {(scope || category) && <p className="memory-receipt-meta">{[scope, category].filter(Boolean).join(' / ')}</p>}
      {id && <code>{id}</code>}
      {ambiguous && Array.isArray(receipt.candidateIds) && <ul>{receipt.candidateIds.filter((id: unknown): id is string =>
        typeof id === 'string').map((id: string) => <li key={id}><code>{id}</code></li>)}</ul>}
      <details><summary>原始 JSON 审计详情</summary><pre>{JSON.stringify(receipt, null, 2)}</pre></details>
    </section>
  );
}
