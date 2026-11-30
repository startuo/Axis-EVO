import { useEffect, useState } from 'react';
import { useSocket } from '../../hooks/useSocket';
import type { Category, MemoryList, MemorySnapshot, Scope } from './types';

export function useMemoryData(
  workspaceId: string, sessionId: string, scope: Scope | 'all', category: Category | '',
) {
  const { request } = useSocket();
  const [revision, setRevision] = useState(0);
  const [failure, setFailure] = useState('');
  const [list, setList] = useState<{ workspaceId: string; value: MemoryList }>();
  const [current, setCurrent] = useState<{ sessionId: string; value: MemorySnapshot | null }>();
  const [busy, setBusy] = useState(false);

  useEffect(() => {
    if (!workspaceId) return;
    let cancelled = false;
    setFailure('');
    void request<MemoryList>('memory.list', { workspaceId, scope, ...(category ? { category } : {}) })
      .then(value => { if (!cancelled) setList({ workspaceId, value }); })
      .catch(error => { if (!cancelled) setFailure(String(error.message ?? error)); });
    return () => { cancelled = true; };
  }, [request, workspaceId, scope, category, revision]);

  useEffect(() => {
    if (!sessionId) return;
    let cancelled = false;
    void request<{ snapshot: MemorySnapshot | null; workspaceId: string }>('memory.snapshot', { sessionId })
      .then(result => {
        if (!cancelled && result.workspaceId === workspaceId) setCurrent({ sessionId, value: result.snapshot });
      })
      .catch(error => { if (!cancelled) setFailure(String(error.message ?? error)); });
    return () => { cancelled = true; };
  }, [request, workspaceId, sessionId, revision]);

  async function mutate(method: string, details: Record<string, unknown>) {
    setBusy(true);
    setFailure('');
    try {
      await request(method, { workspaceId, ...details });
      setRevision(value => value + 1);
      return true;
    } catch (error) {
      setFailure(error instanceof Error ? error.message : String(error));
      return false;
    } finally {
      setBusy(false);
    }
  }

  return { list: list?.workspaceId === workspaceId ? list.value : undefined,
    snapshot: current?.sessionId === sessionId ? current.value : null, busy, failure, mutate,
    refresh: () => setRevision(value => value + 1) };
}
