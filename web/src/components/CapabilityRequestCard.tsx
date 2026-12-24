/**
 * Inline authorization guidance card shown below rejected tool calls.
 * Product decisions enforced strictly:
 * 1. Execution: ONLY links to settings/execution to configure Docker. Never enables host mode inline.
 * 2. Web: explicit button to enable public read-only web access (disabled while running),
 *    then transitions to retrying the last user turn under the new policy.
 * 3. Browser: instructs the user to attach the tab in the Edge extension and links to Skills.
 * 4. Skills: links to the Axis Skills view without prefilling any local path.
 */
import { useEffect, useRef, useState } from 'react';
import { Check, Container, Globe, MonitorSmartphone, ShieldAlert, Sparkles } from 'lucide-react';
import type { CapabilityKind, Item } from '@axis/protocol';
import type { Route } from '../hooks/useHashRoute';
import { useSocket } from '../hooks/useSocket';
import { errorMessage } from '../lib/format';
import './capability.css';

const ERROR_CODE_CAPABILITY: Record<string, { capability: CapabilityKind; settingsSection: string }> = {
  EXECUTION_NOT_AUTHORIZED: { capability: 'execution', settingsSection: 'execution' },
  WEB_ACCESS_DENIED: { capability: 'web', settingsSection: 'permissions' },
  BROWSER_NOT_ATTACHED: { capability: 'browser', settingsSection: 'skills' },
  SKILL_PATH_INVALID: { capability: 'skills', settingsSection: 'skills' },
  SKILL_SOURCE_DENIED: { capability: 'skills', settingsSection: 'skills' },
};

const DEFAULT_SECTION: Record<CapabilityKind, string> = {
  execution: 'execution',
  web: 'permissions',
  browser: 'skills',
  skills: 'skills',
};

const CODE_RE = /^[A-Z][A-Z0-9]*(?:_[A-Z0-9]+)+$/;

export interface CapabilityRejection {
  capability: CapabilityKind;
  settingsSection: string;
  errorCode?: string;
  hint?: string;
}

export interface CapabilityActionContext {
  workspaceId?: string | null;
  running?: boolean;
  onNavigate?: (route: Route, section?: string) => void;
  onRetryLastUserTurn?: () => Promise<void> | void;
  onNotify?: (kind: 'info' | 'success' | 'warn' | 'error', text: string) => void;
}

function extractErrorCode(item?: Item): string | undefined {
  if (!item) return undefined;
  const fromMeta = item.metadata?.errorCode;
  if (typeof fromMeta === 'string' && fromMeta.trim()) return fromMeta.trim();
  if (typeof item.error === 'string' && CODE_RE.test(item.error.trim())) return item.error.trim();
  return undefined;
}

export function resolveCapabilityRejection(call: Item, result?: Item): CapabilityRejection | null {
  const status = result?.status ?? call.status;
  const errorCode = extractErrorCode(result) ?? extractErrorCode(call);
  const mapped = errorCode ? ERROR_CODE_CAPABILITY[errorCode] : undefined;
  const metaCapability = result?.metadata?.capability ?? call.metadata?.capability;
  const capability = metaCapability ?? mapped?.capability;
  if (!capability) return null;
  if (status !== 'rejected' && !mapped) return null;

  const settingsSection = result?.metadata?.settingsSection
    ?? call.metadata?.settingsSection
    ?? mapped?.settingsSection
    ?? DEFAULT_SECTION[capability];

  const rawHint = result?.error ?? call.error;
  const hint = rawHint && rawHint !== errorCode ? rawHint : undefined;

  return {
    capability,
    settingsSection,
    errorCode,
    hint,
  };
}

export interface CapabilityRequestCardProps extends CapabilityActionContext {
  rejection: CapabilityRejection;
  standalone?: boolean;
}

function defaultNavigate(route: Route, section?: string) {
  window.location.hash = section ? `#/${route}/${section}` : `#/${route}`;
}

export function CapabilityRequestCard({
  rejection,
  workspaceId,
  running = false,
  onNavigate,
  onRetryLastUserTurn,
  onNotify,
  standalone = false,
}: CapabilityRequestCardProps) {
  const { request } = useSocket();
  const navigate = onNavigate ?? defaultNavigate;

  const [webBusy, setWebBusy] = useState(false);
  const [webEnabled, setWebEnabled] = useState(false);
  const [retrying, setRetrying] = useState(false);
  const [actionError, setActionError] = useState('');
  const mountedRef = useRef(true);
  const activeWorkspaceIdRef = useRef(workspaceId ?? null);
  const webEnableInFlightRef = useRef(false);
  const retryInFlightRef = useRef(false);

  useEffect(() => {
    mountedRef.current = true;
    return () => {
      mountedRef.current = false;
    };
  }, []);

  useEffect(() => {
    activeWorkspaceIdRef.current = workspaceId ?? null;
    webEnableInFlightRef.current = false;
    retryInFlightRef.current = false;
    setWebBusy(false);
    setWebEnabled(false);
    setRetrying(false);
    setActionError('');
  }, [workspaceId]);

  const { capability, errorCode, settingsSection, hint } = rejection;

  const enableWebAccess = async () => {
    if (!workspaceId || running || webBusy || webEnableInFlightRef.current) return;
    const targetWorkspaceId = workspaceId;
    webEnableInFlightRef.current = true;
    setWebBusy(true);
    setActionError('');
    try {
      await request('workspace.setWebPolicy', {
        workspaceId: targetWorkspaceId,
        webAccess: 'public',
      });
      if (!mountedRef.current || activeWorkspaceIdRef.current !== targetWorkspaceId) return;
      setWebEnabled(true);
      onNotify?.('success', '已开启公网只读检索（当前轮已绑定旧策略，新一轮生效）');
    } catch (error) {
      if (!mountedRef.current || activeWorkspaceIdRef.current !== targetWorkspaceId) return;
      const msg = errorMessage(error);
      setActionError(msg);
      onNotify?.('error', `开启公网只读失败：${msg}`);
    } finally {
      if (activeWorkspaceIdRef.current === targetWorkspaceId) {
        webEnableInFlightRef.current = false;
        if (mountedRef.current) setWebBusy(false);
      }
    }
  };

  const retryTurn = async () => {
    if (!onRetryLastUserTurn || running || retrying || retryInFlightRef.current) return;
    const targetWorkspaceId = workspaceId ?? null;
    retryInFlightRef.current = true;
    setRetrying(true);
    setActionError('');
    try {
      await onRetryLastUserTurn();
    } catch (error) {
      if (!mountedRef.current || activeWorkspaceIdRef.current !== targetWorkspaceId) return;
      setActionError(errorMessage(error));
    } finally {
      if (activeWorkspaceIdRef.current === targetWorkspaceId) {
        retryInFlightRef.current = false;
        if (mountedRef.current) setRetrying(false);
      }
    }
  };

  const cardClass = `cap-req-card${standalone ? ' standalone' : ''}${webEnabled ? ' enabled' : ''}`;

  if (capability === 'execution') {
    return (
      <aside className={cardClass} aria-label="命令执行权限引导">
        <div className="cap-req-head">
          <Container size={15} className="cap-req-icon" aria-hidden />
          <span className="cap-req-title">当前工作区未配置命令执行</span>
          {errorCode && <code className="cap-req-code">{errorCode}</code>}
        </div>
        <p className="cap-req-desc">
          命令执行需要在设置页按工作区配置 Docker 隔离执行环境，对话内不直接开启本机命令执行。
        </p>
        {hint && <p className="cap-req-desc">{hint}</p>}
        <div className="cap-req-actions">
          <button
            type="button"
            className="button primary cap-btn"
            onClick={() => navigate('settings', settingsSection || 'execution')}
          >
            前往设置配置 Docker
          </button>
        </div>
      </aside>
    );
  }

  if (capability === 'web') {
    return (
      <aside className={cardClass} aria-label="联网检索权限引导">
        <div className="cap-req-head">
          {webEnabled
            ? <Check size={15} className="cap-req-icon" aria-hidden />
            : <Globe size={15} className="cap-req-icon" aria-hidden />}
          <span className="cap-req-title">
            {webEnabled ? '已开启公网只读检索' : '当前工作区未开启公网只读检索'}
          </span>
          {errorCode && <code className="cap-req-code">{errorCode}</code>}
        </div>
        {webEnabled ? (
          <p className="cap-req-ok" role="status">
            当前轮已绑定旧策略，新一轮生效。
          </p>
        ) : (
          <p className="cap-req-desc">
            仅开放公网只读 HTTPS 检索，不开放内网或回环地址，抓取正文按不可信材料隔离处理。
          </p>
        )}
        {!webEnabled && running && (
          <p className="cap-req-note" role="status">
            本轮结束后可开启
          </p>
        )}
        {actionError && (
          <p className="cap-req-error" role="alert">
            {actionError}
          </p>
        )}
        <div className="cap-req-actions">
          {webEnabled ? (
            onRetryLastUserTurn && (
              <button
                type="button"
                className="button primary cap-btn"
                disabled={running || retrying}
                onClick={() => void retryTurn()}
              >
                {retrying ? '正在重试…' : '以新权限重试上一轮'}
              </button>
            )
          ) : (
            <button
              type="button"
              className="button primary cap-btn"
              disabled={running || webBusy || !workspaceId}
              title={running ? '本轮结束后可开启' : undefined}
              onClick={() => void enableWebAccess()}
            >
              {webBusy ? '开启中…' : '开启公网只读'}
            </button>
          )}
          <button
            type="button"
            className="button cap-btn"
            onClick={() => navigate('settings', settingsSection || 'permissions')}
          >
            打开权限设置
          </button>
        </div>
      </aside>
    );
  }

  if (capability === 'browser') {
    return (
      <aside className={cardClass} aria-label="浏览器连接引导">
        <div className="cap-req-head">
          <MonitorSmartphone size={15} className="cap-req-icon" aria-hidden />
          <span className="cap-req-title">尚未附加 Edge 浏览器标签页</span>
          {errorCode && <code className="cap-req-code">{errorCode}</code>}
        </div>
        <p className="cap-req-desc">
          请在 Edge 扩展中将当前标签页附加到本轮，或在技能库页面检查并绑定浏览器标签页。
        </p>
        <div className="cap-req-actions">
          <button
            type="button"
            className="button cap-btn"
            onClick={() => navigate('skills')}
          >
            前往浏览器管理
          </button>
        </div>
      </aside>
    );
  }

  if (capability === 'skills') {
    return (
      <aside className={cardClass} aria-label="Axis 技能库引导">
        <div className="cap-req-head">
          <Sparkles size={15} className="cap-req-icon" aria-hidden />
          <span className="cap-req-title">技能来源不可用</span>
          {errorCode && <code className="cap-req-code">{errorCode}</code>}
        </div>
        <p className="cap-req-desc">
          请在 Axis 技能库中查看或导入技能，模型会在技能库中自动查找适配技能。
        </p>
        <div className="cap-req-actions">
          <button
            type="button"
            className="button primary cap-btn"
            onClick={() => navigate('skills')}
          >
            前往 Axis 技能库
          </button>
        </div>
      </aside>
    );
  }

  return (
    <aside className={cardClass} aria-label="能力授权引导">
      <div className="cap-req-head">
        <ShieldAlert size={15} className="cap-req-icon" aria-hidden />
        <span className="cap-req-title">当前操作需要工作区授权</span>
        {errorCode && <code className="cap-req-code">{errorCode}</code>}
      </div>
    </aside>
  );
}
