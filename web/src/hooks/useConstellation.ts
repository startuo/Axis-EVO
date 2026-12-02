import { useEffect, useState } from 'react';
import type { Constellation } from '../lib/constellation';
import { useSocket, useSocketStatus } from './useSocket';

export function useConstellation(workspaceId?: string | null, conversationId?: string | null, summary = true) {
  const { request } = useSocket();
  const status = useSocketStatus();
  const key = [workspaceId, conversationId, summary].join('/');
  const [state, setState] = useState<{ key: string; data?: Constellation; error?: string }>();
  const [revision, setRevision] = useState(0);

  useEffect(() => {
    if (!workspaceId || status !== 'open' || import.meta.env.MODE === 'test') return;
    let active = true;
    let pending = false;
    const refresh = async () => {
      if (pending) return;
      pending = true;
      try {
        const result = await request<Constellation>('constellation.read', {
          workspaceId, ...(conversationId ? { conversationId } : {}), summary: String(summary),
        });
        if (active) setState({ key, data: result });
      } catch (error) {
        if (active) setState({ key, error: error instanceof Error ? error.message : String(error) });
      } finally {
        pending = false;
      }
    };
    void refresh();
    const timer = summary ? window.setInterval(() => {
      if (document.visibilityState === 'visible') void refresh();
    }, 15000) : undefined;
    return () => { active = false; window.clearInterval(timer); };
  }, [request, workspaceId, conversationId, key, revision, status, summary]);

  return { ...(state?.key === key ? state : undefined), reload: () => setRevision(value => value + 1) };
}
