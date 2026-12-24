/** 权限：默认模式 + 命令规则编辑（allow / prompt / deny，首个匹配生效）。 */
import { useEffect, useState } from 'react';
import { Globe, LoaderCircle, Plus, Shield, Trash2 } from 'lucide-react';
import type { PermissionMode, Settings, Workspace } from '@axis/protocol';
import type { useSocket } from '../../../hooks/useSocket';
import { useToast } from '../../../components/Toasts';
import { MODE_LABEL, MODE_ORDER, errorMessage } from '../../../lib/format';
import { EmptyHint, Field, SectionHeader, Select, TextInput } from '../ui';
import { WorkspaceModeControl } from './WorkspaceSection';

type CommandRule = Settings['commandRules'][number];
type RuleAction = CommandRule['action'];

const ACTION_LABEL: Record<RuleAction, string> = { allow: '允许', prompt: '询问', deny: '拒绝' };
const ACTION_ORDER: RuleAction[] = ['allow', 'prompt', 'deny'];

export interface PermissionsSectionProps {
  settings: Settings | null;
  updateSettings: (patch: Partial<Settings>) => Promise<Settings>;
}

export function WorkspacePermissionsSection({ workspaces, request }: {
  workspaces: Workspace[];
  request: ReturnType<typeof useSocket>['request'];
}) {
  return (
    <section className="set-section" aria-label="权限">
      <SectionHeader
        icon={Shield}
        title="权限"
        description="按工作区管理文件读写权限与免 Key 公网只读检索（web_search / web_fetch）。凭据目录与未授权本地目录始终保持物理隔离。"
      />
      <div className="set-list">
        {!workspaces.length && <EmptyHint>请先授权工作区。</EmptyHint>}
        {workspaces.map((workspace) => (
          <WorkspacePermissionCard key={workspace.id} workspace={workspace} request={request} />
        ))}
      </div>
    </section>
  );
}

function WorkspacePermissionCard({ workspace, request }: {
  workspace: Workspace;
  request: ReturnType<typeof useSocket>['request'];
}) {
  const toast = useToast();
  const [webAccess, setWebAccess] = useState<'off' | 'public'>(workspace.webAccess === 'public' ? 'public' : 'off');
  const [webProxy, setWebProxy] = useState<string>(workspace.webProxy ?? 'system');
  const [domainsText, setDomainsText] = useState<string>((workspace.webAllowedDomains ?? []).join(', '));
  const [busy, setBusy] = useState(false);

  useEffect(() => {
    setWebAccess(workspace.webAccess === 'public' ? 'public' : 'off');
    setWebProxy(workspace.webProxy ?? 'system');
    setDomainsText((workspace.webAllowedDomains ?? []).join(', '));
  }, [workspace.webAccess, workspace.webProxy, workspace.webAllowedDomains]);

  const parsedDomains = () => domainsText
    .split(/[\n,，]+/)
    .map((entry) => entry.trim())
    .filter(Boolean);

  const saveWebPolicy = async () => {
    setBusy(true);
    try {
      await request('workspace.setWebPolicy', {
        workspaceId: workspace.id,
        webAccess,
        webAllowedDomains: parsedDomains(),
        webProxy,
      });
      toast.push('success', `${workspace.name} 的联网检索策略已保存`);
    } catch (error) {
      toast.push('error', `保存失败：${errorMessage(error)}`);
    } finally {
      setBusy(false);
    }
  };

  return (
    <div className="set-row set-row-col">
      <div className="set-row-line">
        <div className="set-row-main">
          <div className="set-row-title">{workspace.name}</div>
          <code className="set-row-path" title={workspace.path}>{workspace.path}</code>
        </div>
        <div className="set-row-actions"><WorkspaceModeControl workspace={workspace} request={request} /></div>
      </div>

      <div className="set-web-panel">
        <div className="set-web-head">
          <Globe size={14} aria-hidden />
          <span>联网只读检索（web_search / web_fetch）</span>
        </div>
        <div className="set-form-grid">
          <Field label="公网检索权限" hint="免 API Key，仅允许标准 HTTPS (443) 公开页面只读抓取。">
            <Select
              aria-label={`${workspace.name} 联网只读检索`}
              value={webAccess}
              disabled={busy}
              onChange={(event) => setWebAccess(event.target.value as 'off' | 'public')}
            >
              <option value="off">关闭（默认离线）</option>
              <option value="public">允许公网只读检索</option>
            </Select>
          </Field>
          <Field label="联网代理模式" hint="使用系统代理时自动跟随本机网络配置。">
            <Select
              aria-label={`${workspace.name} 联网代理`}
              value={webProxy === 'direct' ? 'direct' : 'system'}
              disabled={busy || webAccess === 'off'}
              onChange={(event) => setWebProxy(event.target.value)}
            >
              <option value="system">跟随系统代理</option>
              <option value="direct">直连公网</option>
            </Select>
          </Field>
        </div>
        {webAccess === 'public' && (
          <Field label="域名白名单（可选）" hint="逗号或换行分隔，例如 docs.python.org, github.com。留空表示允许所有合规公网 HTTPS 域名。">
            <TextInput
              aria-label={`${workspace.name} 联网域名白名单`}
              value={domainsText}
              disabled={busy}
              placeholder="留空不限域名，或填写 docs.python.org, github.com"
              onChange={(event) => setDomainsText(event.target.value)}
            />
          </Field>
        )}
        <div className="set-web-foot">
          <span className="set-field-hint">
            自动拦截内网 IP、本机回环与越界重定向，不发送 Cookie 与凭据，抓取正文一律按不可信材料隔离处理。
          </span>
          <button type="button" className="button primary" disabled={busy} onClick={() => void saveWebPolicy()}>
            {busy && <LoaderCircle size={14} className="spin" aria-hidden />} 保存联网策略
          </button>
        </div>
      </div>
    </div>
  );
}

export function PermissionsSection({ settings, updateSettings }: PermissionsSectionProps) {
  const toast = useToast();
  const [rules, setRules] = useState<CommandRule[]>(settings?.commandRules ?? []);
  const [dirty, setDirty] = useState(false);
  const [busy, setBusy] = useState(false);

  useEffect(() => {
    if (!dirty) setRules(settings?.commandRules ?? []);
  }, [settings?.commandRules, dirty]);

  const setDefaultMode = async (mode: PermissionMode) => {
    try {
      await updateSettings({ defaultMode: mode });
      toast.push('success', '默认权限模式已更新');
    } catch (e) {
      toast.push('error', `更新失败：${errorMessage(e)}`);
    }
  };

  const editRule = (index: number, patch: Partial<CommandRule>) => {
    setRules((cur) => cur.map((r, i) => (i === index ? { ...r, ...patch } : r)));
    setDirty(true);
  };
  const addRule = () => { setRules((cur) => [...cur, { pattern: '', action: 'prompt' }]); setDirty(true); };
  const removeRule = (index: number) => { setRules((cur) => cur.filter((_, i) => i !== index)); setDirty(true); };

  const save = async () => {
    const cleaned = rules.filter((r) => r.pattern.trim().length > 0).map((r) => ({ ...r, pattern: r.pattern.trim() }));
    setBusy(true);
    try {
      await updateSettings({ commandRules: cleaned });
      setRules(cleaned);
      setDirty(false);
      toast.push('success', '命令规则已保存');
    } catch (e) {
      toast.push('error', `保存失败：${errorMessage(e)}`);
    } finally {
      setBusy(false);
    }
  };

  return (
    <section className="set-section" aria-label="权限">
      <SectionHeader icon={Shield} title="权限" description="设定新会话的默认权限模式，并配置 shell 命令规则。规则按顺序匹配，首个命中生效；未命中的危险命令仍会触发审批。" />

      <div className="set-card">
        <Field label="默认权限模式" hint="新会话默认采用此模式；单个会话仍可在聊天中临时调整。">
          <Select value={settings?.defaultMode ?? 'workspace-write'} onChange={(e) => void setDefaultMode(e.target.value as PermissionMode)} aria-label="默认权限模式">
            {MODE_ORDER.map((m) => <option key={m} value={m}>{MODE_LABEL[m]}</option>)}
          </Select>
        </Field>
      </div>

      <div className="set-card">
        <div className="set-card-head">
          <h3 className="set-card-title">命令规则</h3>
          <button className="button" onClick={addRule}><Plus size={14} aria-hidden /> 添加规则</button>
        </div>
        {rules.length === 0 && <EmptyHint>暂无自定义规则。例如允许 <code>npm test</code>、拒绝 <code>rm -rf</code>。</EmptyHint>}
        <div className="set-rules">
          {rules.map((rule, i) => (
            <div key={i} className="set-rule-row">
              <TextInput
                value={rule.pattern}
                onChange={(e) => editRule(i, { pattern: e.target.value })}
                placeholder="命令匹配模式，例如 npm test"
                aria-label={`规则 ${i + 1} 模式`}
                className="set-rule-pattern"
              />
              <Select value={rule.action} onChange={(e) => editRule(i, { action: e.target.value as RuleAction })} aria-label={`规则 ${i + 1} 动作`}>
                {ACTION_ORDER.map((a) => <option key={a} value={a}>{ACTION_LABEL[a]}</option>)}
              </Select>
              <button className="icon-button set-danger" aria-label={`删除规则 ${i + 1}`} onClick={() => removeRule(i)}>
                <Trash2 size={15} aria-hidden />
              </button>
            </div>
          ))}
        </div>
        <div className="set-form-actions">
          <button className="button primary" onClick={() => void save()} disabled={busy || !dirty}>
            {busy && <LoaderCircle size={14} className="spin" aria-hidden />} 保存规则
          </button>
          {dirty && <span className="set-dirty-note">有未保存的更改</span>}
        </div>
      </div>
    </section>
  );
}
