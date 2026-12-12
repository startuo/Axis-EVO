import { useEffect, useState } from 'react';
import type { SettingsData } from '../useSettingsData';

interface UpdateStatus {
  enabled: boolean;
  currentVersion: string;
  available: boolean;
  downloaded: boolean;
  pending: boolean;
  applySupported?: boolean;
  installerPath?: string;
  release: { version: string; sizeBytes: number; releaseNotes: string } | null;
}

type Action = 'check' | 'download' | 'apply';

export function UpdatesSection({ request }: { request: SettingsData['request'] }) {
  const [status, setStatus] = useState<UpdateStatus>();
  const [busy, setBusy] = useState<Action>();
  const [notice, setNotice] = useState('');
  const [error, setError] = useState('');
  useEffect(() => {
    let current = true;
    request<UpdateStatus>('updates.status').then(value => { if (current) setStatus(value); },
      () => { if (current) setError('无法读取当前版本。'); });
    return () => { current = false; };
  }, [request]);

  async function run(action: Action) {
    setBusy(action);
    setNotice('');
    setError('');
    try {
      const next = await request<UpdateStatus>(`updates.${action}`);
      setStatus(next);
      setNotice(action === 'apply' ? '数据库已备份，正在退出工作台并启动安装。'
        : action === 'download' ? '安装包的大小与 SHA-256 校验通过。'
          : next.available ? '有可用更新。' : '当前已经是最新版本。');
    } catch (caught) {
      if (action !== 'apply') {
        setStatus(previous => previous && {
          ...previous, downloaded: false, installerPath: undefined,
          ...(action === 'check' && { available: false, release: null }),
        });
      }
      setError(caught instanceof Error ? caught.message : '更新操作失败。');
    } finally {
      setBusy(undefined);
    }
  }

  return (
    <section className="set-section" aria-label="版本与更新">
      <h2>版本与更新</h2>
      {status && <p>当前版本 {status.currentVersion}</p>}
      {status && !status.enabled && <p>请通过 Windows 桌面启动器执行更新。</p>}
      {status?.enabled && status.applySupported === false && (
        <p>这里提供 Windows 独立安装包。便携版和 Velopack 版请通过原分发渠道更新。</p>
      )}
      {status?.release && <>
        <p>可用版本 {status.release.version}，{(status.release.sizeBytes / 1024 ** 2).toFixed(1)} MiB</p>
        <p>{status.release.releaseNotes}</p>
      </>}
      {status?.enabled && <div className="set-actions">
        <button className="button" disabled={!!busy || status.pending} onClick={() => void run('check')}>检查更新</button>
        {status.available && <button className="button" disabled={!!busy || status.pending} onClick={() => void run('download')}>下载并校验</button>}
        {status.downloaded && status.applySupported !== false && <button className="button" disabled={!!busy || status.pending} onClick={() => void run('apply')}>重启并安装更新</button>}
      </div>}
      {!busy && status?.downloaded && status.applySupported === false && (
        <p>请先从系统托盘选择“退出 Axis-Evo”，再手动运行已校验的独立安装包。
          {status.installerPath && <><br /><code className="set-installer-path">{status.installerPath}</code></>}
        </p>
      )}
      {busy && <p role="status">{busy === 'check' ? '正在检查更新…' : busy === 'download' ? '正在下载并校验…' : '正在备份数据库…'}</p>}
      {notice && <p role="status">{notice}</p>}
      {error && <p role="alert">{error}</p>}
    </section>
  );
}
