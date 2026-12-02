import { useEffect, useState } from 'react';
import { useSocket } from '../../hooks/useSocket';
import type { EvidenceArtifact } from './EvidenceDrawer';

export function CanvasArtifact({ artifactId, onLocate }: { artifactId: string; onLocate: (path: string) => void }) {
  const { request } = useSocket();
  const [data, setData] = useState<EvidenceArtifact>();
  const [error, setError] = useState('');
  useEffect(() => {
    let active = true;
    void request<EvidenceArtifact>('artifact.read', { artifactId }).then(
      result => { if (active) setData(result); },
      reason => { if (active) setError(reason instanceof Error ? reason.message : String(reason)); },
    );
    return () => { active = false; };
  }, [request, artifactId]);
  return <section className="right-artifact">
    {error ? <p role="alert">{error}</p> : !data ? <p role="status">正在核验已留档输出…</p> : <>
      <h2>{data.path}</h2>
      <p>{data.verified ? '留档字节已核验，与工作区一致'
        : data.historicalVerified ? '留档字节已核验，当前文件未确认一致' : '字节核验状态未确认'}</p>
      <button className="button" type="button" onClick={() => onLocate(data.path)}>定位文件</button>
      {typeof data.content === 'string' && <pre>{data.content}</pre>}
    </>}
  </section>;
}
