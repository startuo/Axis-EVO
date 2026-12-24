/**
 * Compact capability status strip inside the composer header.
 * - Execution: read-only status chip; clicking ONLY navigates to settings/execution
 *   so users configure Docker execution there (never enables host mode inline).
 * - Web access: explicit confirmation popover to toggle public read-only search/fetch,
 *   locked while a turn is running.
 * - Skills: shows active Axis skills + enabled skills sources count and navigates to
 *   the Axis Skills view (never prefills any local directory path).
 * - Browser: read-only attachment status with Edge extension guidance popover.
 */
import { useCallback, useEffect, useRef, useState } from 'react';
import { Container, Globe, MonitorSmartphone, Sparkles, Terminal } from 'lucide-react';
import type { Workspace } from '@axis/protocol';
import { useClickOutside } from '../hooks/useClickOutside';
import type { Route } from '../hooks/useHashRoute';
import { useSocket, useSocketEvent } from '../hooks/useSocket';
import { errorMessage } from '../lib/format';
import './capability.css';

type ExecutionState = 'off' | 'docker' | 'host';

interface ExecutionResponse {
  policy?: {
    enabled?: boolean;
    mode?: string;
  };
}

interface SkillListResponse {
  skills?: Array<{ status?: string }>;
}

interface WorkspaceSourcesResponse {
  sources?: Array<{ kind?: string; enabled?: boolean; revokedAt?: string | null; status?: string }>;
}

interface BrowserStatusResponse {
  attached?: boolean;
  bindings?: Array<{ active?: boolean }>;
  instances?: Array<{ connected?: boolean }>;
}

export interface CapabilityStripProps {
  workspace: Workspace;
  running: boolean;
  onNavigate?: (route: Route, section?: string) => void;
  onNotify?: (kind: 'info' | 'success' | 'warn' | 'error', text: string) => void;
}

function defaultNavigate(route: Route, section?: string) {
  window.location.hash = section ? `#/${route}/${section}` : `#/${route}`;
}

export function CapabilityStrip({ workspace, running, onNavigate, onNotify }: CapabilityStripProps) {
  const { request } = useSocket();
  const navigate = onNavigate ?? defaultNavigate;

  const [execState, setExecState] = useState<ExecutionState>('off');
  const [webAccess, setWebAccess] = useState<'off' | 'public'>(
    workspace.webAccess === 'public' ? 'public' : 'off',
  );
  const [skillCount, setSkillCount] = useState<number>(0);
  const [browserAttached, setBrowserAttached] = useState<boolean>(false);
  const [browserConnected, setBrowserConnected] = useState<boolean>(false);

  const [openPopover, setOpenPopover] = useState<'web' | 'browser' | null>(null);
  const [webBusy, setWebBusy] = useState(false);
  const [webError, setWebError] = useState('');

  const stripRef = useRef<HTMLDivElement>(null);
  const mountedRef = useRef(true);
  const activeWorkspaceIdRef = useRef(workspace.id);
  const refreshSeqRef = useRef(0);
  const webToggleInFlightRef = useRef(false);
  useClickOutside(stripRef, () => setOpenPopover(null), openPopover !== null);

  useEffect(() => {
    mountedRef.current = true;
    return () => {
      mountedRef.current = false;
    };
  }, []);

  useEffect(() => {
    activeWorkspaceIdRef.current = workspace.id;
    refreshSeqRef.current += 1;
    webToggleInFlightRef.current = false;
    setOpenPopover(null);
    setWebBusy(false);
    setWebError('');
    setWebAccess(workspace.webAccess === 'public' ? 'public' : 'off');
  }, [workspace.id]);

  useEffect(() => {
    setWebAccess(workspace.webAccess === 'public' ? 'public' : 'off');
  }, [workspace.webAccess]);

  const refresh = useCallback(async () => {
    const targetWorkspaceId = workspace.id;
    const targetPath = workspace.path;
    const seq = ++refreshSeqRef.current;
    const [execRes, skillsRes, sourcesRes, browserRes] = await Promise.allSettled([
      request<ExecutionResponse>('workspace.execution', { workspaceId: targetWorkspaceId }),
      request<SkillListResponse>('skill.list', { workspaceId: targetWorkspaceId, workspacePath: targetPath }),
      request<WorkspaceSourcesResponse>('workspace.sources', { workspaceId: targetWorkspaceId }),
      request<BrowserStatusResponse>('browser.status', {}),
    ]);
    if (!mountedRef.current || refreshSeqRef.current !== seq || activeWorkspaceIdRef.current !== targetWorkspaceId) {
      return;
    }

    if (execRes.status === 'fulfilled' && execRes.value && typeof execRes.value === 'object') {
      const policy = execRes.value.policy;
      if (policy?.enabled) {
        setExecState(policy.mode === 'host' ? 'host' : 'docker');
      } else {
        setExecState('off');
      }
    } else {
      setExecState('off');
    }

    let totalSkills = 0;
    if (skillsRes.status === 'fulfilled' && Array.isArray(skillsRes.value?.skills)) {
      totalSkills += skillsRes.value.skills.filter((item) => item?.status !== 'archived').length;
    }
    if (sourcesRes.status === 'fulfilled' && Array.isArray(sourcesRes.value?.sources)) {
      totalSkills += sourcesRes.value.sources.filter(
        (src) => src?.kind === 'skills' && src.enabled !== false && !src.revokedAt && src.status !== 'revoked',
      ).length;
    }
    setSkillCount(totalSkills);

    if (browserRes.status === 'fulfilled' && browserRes.value && typeof browserRes.value === 'object') {
      const value = browserRes.value;
      const attached = value.attached === true
        || (Array.isArray(value.bindings) && value.bindings.some((binding) => binding?.active === true));
      const connected = Array.isArray(value.instances)
        && value.instances.some((instance) => instance?.connected === true);
      setBrowserAttached(attached);
      setBrowserConnected(connected);
    } else {
      setBrowserAttached(false);
      setBrowserConnected(false);
    }
  }, [request, workspace.id, workspace.path]);

  useEffect(() => {
    void refresh();
  }, [refresh]);

  useSocketEvent((event) => {
    if (event.type === 'workspace.updated' && event.workspace.id === workspace.id) {
      setWebAccess(event.workspace.webAccess === 'public' ? 'public' : 'off');
      void refresh();
    } else if (event.type === 'skill.updated') {
      void refresh();
    }
  });

  useEffect(() => {
    if (!openPopover) return;
    const onKeyDown = (event: KeyboardEvent) => {
      if (event.key === 'Escape' && !event.defaultPrevented && !event.isComposing) {
        event.preventDefault();
        setOpenPopover(null);
      }
    };
    document.addEventListener('keydown', onKeyDown);
    return () => document.removeEventListener('keydown', onKeyDown);
  }, [openPopover]);

  const toggleWebPolicy = async (next: 'off' | 'public') => {
    if (running || webBusy || webToggleInFlightRef.current) return;
    const targetWorkspaceId = workspace.id;
    webToggleInFlightRef.current = true;
    setWebBusy(true);
    setWebError('');
    try {
      await request('workspace.setWebPolicy', {
        workspaceId: targetWorkspaceId,
        webAccess: next,
      });
      if (!mountedRef.current || activeWorkspaceIdRef.current !== targetWorkspaceId) return;
      setWebAccess(next);
      setOpenPopover(null);
      onNotify?.(
        'success',
        next === 'public' ? '已开启公网只读检索（下一轮生效）' : '已关闭联网检索（下一轮生效）',
      );
    } catch (error) {
      if (!mountedRef.current || activeWorkspaceIdRef.current !== targetWorkspaceId) return;
      const message = errorMessage(error);
      setWebError(message);
      onNotify?.('error', `更新联网检索失败：${message}`);
    } finally {
      if (activeWorkspaceIdRef.current === targetWorkspaceId) {
        webToggleInFlightRef.current = false;
        if (mountedRef.current) setWebBusy(false);
      }
    }
  };

  const execLabel = execState === 'docker'
    ? 'Docker 容器'
    : execState === 'host'
      ? '本机受控'
      : '未配置';
  const execTone = execState === 'docker'
    ? 'tone-success'
    : execState === 'host'
      ? 'tone-warn'
      : '';
  const execTitle = execState === 'off'
    ? '前往设置配置 Docker 执行'
    : `命令执行：${execLabel}，点击前往设置调整`;
  const ExecIcon = execState === 'docker' ? Container : Terminal;

  const isWebOn = webAccess === 'public';

  return (
    <div className="cap-strip" ref={stripRef} role="group" aria-label="工作区能力状态">
      <div className="cap-chip-wrap">
        <button
          type="button"
          className={`cap-chip${execTone ? ` ${execTone}` : ''}`}
          title={execTitle}
          aria-label={execState === 'off' ? '命令执行 未配置，前往设置配置 Docker 执行' : `命令执行 ${execLabel}，前往设置`}
          onClick={() => {
            setOpenPopover(null);
            navigate('settings', 'execution');
          }}
        >
          <ExecIcon size={13} aria-hidden />
          <span className="cap-chip-name">命令执行</span>
          <span className="cap-chip-val">{execLabel}</span>
        </button>
      </div>

      <div className="cap-chip-wrap">
        <button
          type="button"
          className={`cap-chip${isWebOn ? ' tone-info' : ''}${openPopover === 'web' ? ' open' : ''}`}
          aria-expanded={openPopover === 'web'}
          aria-label={isWebOn ? '联网 公网只读' : '联网 关'}
          onClick={() => {
            setWebError('');
            setOpenPopover((cur) => (cur === 'web' ? null : 'web'));
          }}
        >
          <Globe size={13} aria-hidden />
          <span className="cap-chip-name">联网</span>
          <span className="cap-chip-val">{isWebOn ? '公网只读' : '关'}</span>
        </button>
        {openPopover === 'web' && (
          <div className="cap-pop" role="dialog" aria-label="联网检索授权设置">
            <div className="cap-pop-title">
              <Globe size={14} aria-hidden />
              <span>{isWebOn ? '公网只读检索已开启' : '开启公网只读检索'}</span>
            </div>
            <p className="cap-pop-desc">
              仅公网只读 HTTPS 检索，内容为不可信材料，不开放内网/回环，仅作用于本工作区，下一轮生效。
            </p>
            {running && (
              <p className="cap-pop-note" role="status">
                本轮结束后可更改授权
              </p>
            )}
            {webError && (
              <p className="cap-pop-error" role="alert">
                {webError}
              </p>
            )}
            <div className="cap-pop-actions">
              {isWebOn ? (
                <button
                  type="button"
                  className="button cap-btn"
                  disabled={running || webBusy}
                  onClick={() => void toggleWebPolicy('off')}
                >
                  {webBusy ? '处理中…' : '关闭联网检索'}
                </button>
              ) : (
                <button
                  type="button"
                  className="button primary cap-btn"
                  disabled={running || webBusy}
                  onClick={() => void toggleWebPolicy('public')}
                >
                  {webBusy ? '处理中…' : '确认开启公网只读'}
                </button>
              )}
              <button
                type="button"
                className="button cap-btn"
                onClick={() => {
                  setOpenPopover(null);
                  navigate('settings', 'permissions');
                }}
              >
                打开权限设置
              </button>
            </div>
          </div>
        )}
      </div>

      <div className="cap-chip-wrap">
        <button
          type="button"
          className={`cap-chip${skillCount > 0 ? ' tone-success' : ''}`}
          title="前往 Axis 技能库管理技能，模型会自动查找适配技能"
          aria-label={skillCount > 0 ? `技能库 ${skillCount}` : '技能库'}
          onClick={() => {
            setOpenPopover(null);
            navigate('skills');
          }}
        >
          <Sparkles size={13} aria-hidden />
          <span className="cap-chip-name">技能库</span>
          {skillCount > 0 && <span className="cap-chip-val">{skillCount}</span>}
        </button>
      </div>

      <div className="cap-chip-wrap">
        <button
          type="button"
          className={`cap-chip${browserAttached ? ' tone-success' : ''}${openPopover === 'browser' ? ' open' : ''}`}
          aria-expanded={openPopover === 'browser'}
          aria-label={browserAttached ? '浏览器 已附加' : '浏览器 未附加'}
          onClick={() => setOpenPopover((cur) => (cur === 'browser' ? null : 'browser'))}
        >
          <MonitorSmartphone size={13} aria-hidden />
          <span className="cap-chip-name">浏览器</span>
          <span className="cap-chip-val">{browserAttached ? '已附加' : '未附加'}</span>
        </button>
        {openPopover === 'browser' && (
          <div className="cap-pop" role="dialog" aria-label="Edge 浏览器连接说明">
            <div className="cap-pop-title">
              <MonitorSmartphone size={14} aria-hidden />
              <span>{browserAttached ? 'Edge 标签页已附加' : 'Edge 浏览器未附加'}</span>
            </div>
            <p className="cap-pop-desc">
              {browserAttached
                ? '当前已有已附加的 Edge 标签页，可在技能库页面查看或切换绑定。'
                : browserConnected
                  ? '已检测到 Edge 扩展连接，请在 Edge 扩展中将当前标签页附加到本轮。'
                  : '请在 Edge 扩展中将当前标签页附加到本轮。'}
            </p>
            <div className="cap-pop-actions">
              <button
                type="button"
                className="button cap-btn"
                onClick={() => {
                  setOpenPopover(null);
                  navigate('skills');
                }}
              >
                前往浏览器管理
              </button>
            </div>
          </div>
        )}
      </div>
    </div>
  );
}
