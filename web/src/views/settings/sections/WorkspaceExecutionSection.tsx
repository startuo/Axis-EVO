import { useEffect, useState, type FormEvent } from 'react';
import { Container, ShieldCheck, Terminal } from 'lucide-react';
import type { Workspace } from '@axis/protocol';
import { errorMessage } from '../../../lib/format';
import { EmptyHint, Field, SectionHeader, Select, TextInput } from '../ui';
import type { SettingsData } from '../useSettingsData';

type ExecutionMode = 'docker' | 'host';
type Check = { name: string; argv: string[] };
type ExecutionPolicy = {
  enabled: boolean;
  mode?: ExecutionMode;
  imageId: string | null;
  timeoutSeconds: number;
  checks: Check[];
  protectedPaths: string[];
  postEditCheck?: Check | null;
};
type HostEnvironment = {
  available: boolean;
  platform?: string;
  pythonExecutable?: string;
  policyMode?: string;
  autoAllowedExamples?: string[];
};
type ExecutionSettings = {
  policy: ExecutionPolicy & { id?: string | null };
  environment: { available: boolean; images: { id: string; name: string }[]; reason?: string };
  hostEnvironment?: HostEnvironment;
};
type Request = SettingsData['request'];

const HOST_CHECK_PRESETS: { label: string; check: Check }[] = [
  { label: 'pytest', check: { name: 'Pytest 测试', argv: ['python', '-m', 'pytest', '-q'] } },
  { label: 'unittest', check: { name: 'Unittest 测试', argv: ['python', '-m', 'unittest', 'discover'] } },
  { label: 'npm test', check: { name: '前端单测', argv: ['npm', 'test'] } },
  { label: 'npm typecheck', check: { name: '类型检查', argv: ['npm', 'run', 'typecheck'] } },
  { label: 'vitest run', check: { name: 'Vitest 测试', argv: ['npx', 'vitest', 'run'] } },
];

const lines = (value: string) => value.split('\n').map((line) => line.trim()).filter(Boolean);

function splitSimpleArgv(line: string): string[] {
  const tokens: string[] = [];
  let current = '';
  let quote: '"' | "'" | null = null;
  for (let i = 0; i < line.length; i += 1) {
    const ch = line[i]!;
    if (quote) {
      if (ch === quote) quote = null;
      else current += ch;
    } else if (ch === '"' || ch === "'") {
      quote = ch;
    } else if (/\s/.test(ch)) {
      if (current) {
        tokens.push(current);
        current = '';
      }
    } else {
      current += ch;
    }
  }
  if (quote) throw new Error('命令中的引号未闭合。');
  if (current) tokens.push(current);
  return tokens;
}

function parseCheck(line: string, fallbackName: string, mode: ExecutionMode): Check {
  let parsed: unknown;
  try {
    if (line.startsWith('[') || line.startsWith('{')) {
      parsed = JSON.parse(line);
    } else {
      parsed = mode === 'host' ? splitSimpleArgv(line) : ['/bin/sh', '-c', line];
    }
  } catch (failure) {
    if (failure instanceof Error && failure.message.includes('引号')) throw failure;
    throw new Error('命令的 JSON 格式无效。');
  }
  const object = !Array.isArray(parsed) && parsed && typeof parsed === 'object'
    ? parsed as Record<string, unknown> : undefined;
  const name = object ? object.name : fallbackName;
  const argv = object ? object.argv : parsed;
  if (typeof name !== 'string' || !name.trim() || name.length > 80 || !Array.isArray(argv)
      || argv.length < 1 || argv.length > 64 || !argv[0]
      || argv.some((argument) => typeof argument !== 'string' || argument.includes('\u0000'))) {
    throw new Error('检查需要名称和非空命令参数。');
  }
  return { name, argv };
}

export function WorkspaceExecutionSection({ workspaces, request }: { workspaces: Workspace[]; request: Request }) {
  const [selected, setSelected] = useState('');
  const workspace = workspaces.find((entry) => entry.id === selected) ?? workspaces[0];
  return (
    <section className="set-section" aria-label="项目命令与验证">
      <SectionHeader
        icon={Terminal}
        title="项目命令与验证"
        description="按工作区选择 Docker 隔离容器或本机受控执行（免 Docker）。本机模式下白名单验证命令自动放行，其余命令均需你在对话中人工批准。"
      />
      {!workspace ? <EmptyHint>先在工作区设置中授权一个目录。</EmptyHint> : (
        <>
          <Field label="执行授权所属工作区">
            <Select value={workspace.id} onChange={(event) => setSelected(event.target.value)}>
              {workspaces.map((entry) => <option key={entry.id} value={entry.id}>{entry.name}</option>)}
            </Select>
          </Field>
          <ExecutionLoader key={workspace.id} workspaceId={workspace.id} request={request} />
        </>
      )}
    </section>
  );
}

function ExecutionLoader({ workspaceId, request }: { workspaceId: string; request: Request }) {
  const [value, setValue] = useState<ExecutionSettings | null>(null);
  const [error, setError] = useState('');
  const [loading, setLoading] = useState(true);
  const [saved, setSaved] = useState(false);
  const [revision, setRevision] = useState(0);

  useEffect(() => {
    let active = true;
    request<ExecutionSettings>('workspace.execution', { workspaceId }).then((result) => {
      if (active) setValue(result);
    }).catch((failure: unknown) => {
      if (active) setError(errorMessage(failure));
    }).finally(() => {
      if (active) setLoading(false);
    });
    return () => { active = false; };
  }, [request, revision, workspaceId]);

  const refresh = () => { setError(''); setLoading(true); setRevision((count) => count + 1); };
  return (
    <>
      <div><button className="button" disabled={loading} onClick={refresh}>刷新执行环境</button></div>
      {error && <p className="set-test-result fail" role="alert">{error}</p>}
      {loading && <p role="status">正在检查本机执行环境…</p>}
      {value && (
        <>
          <ExecutionForm
            key={value.policy.id ?? 'unconfigured'}
            value={value}
            disabled={loading || !!error}
            onEdit={() => setSaved(false)}
            onSave={async (policy) => {
              const confirmed = await request<ExecutionSettings['policy']>('workspace.setExecution', { workspaceId, policy });
              setValue((current) => current && { ...current, policy: confirmed });
              setSaved(true);
            }}
          />
          {saved && <p className="set-test-result ok" role="status">执行授权已保存</p>}
        </>
      )}
    </>
  );
}

function ExecutionForm({ value, disabled, onEdit, onSave }: {
  value: ExecutionSettings; disabled: boolean; onEdit: () => void;
  onSave: (policy: ExecutionPolicy) => Promise<void>;
}) {
  const initialMode: ExecutionMode = value.policy.mode === 'host' ? 'host' : 'docker';
  const [mode, setMode] = useState<ExecutionMode>(initialMode);
  const [enabled, setEnabled] = useState(value.policy.enabled);
  const [imageId, setImageId] = useState(value.policy.imageId ?? '');
  const [timeout, setTimeoutValue] = useState(String(value.policy.timeoutSeconds));
  const [checks, setChecks] = useState(value.policy.checks.map((check) => JSON.stringify(check)).join('\n'));
  const [paths, setPaths] = useState(value.policy.protectedPaths.join('\n'));
  const [hook, setHook] = useState(value.policy.postEditCheck ? JSON.stringify(value.policy.postEditCheck) : '');
  const [error, setError] = useState('');
  const [saving, setSaving] = useState(false);

  const imageAvailable = value.environment.images.some((image) => image.id === imageId);
  const canSave = !disabled && !saving && (
    !enabled || mode === 'host' || (value.environment.available && imageAvailable)
  );

  const appendPreset = (preset: Check) => {
    const existing = lines(checks);
    if (existing.length >= 8) return;
    const serialized = JSON.stringify(preset);
    if (existing.includes(serialized)) return;
    setChecks(existing.length ? `${checks.trimEnd()}\n${serialized}` : serialized);
    onEdit();
  };

  async function save(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    if (!canSave) return;
    setError('');
    setSaving(true);
    try {
      const timeoutSeconds = Number(timeout);
      if (!Number.isInteger(timeoutSeconds) || timeoutSeconds < 1 || timeoutSeconds > 120) {
        throw new Error('单次命令时限须为 1–120 秒。');
      }
      const configuredChecks = lines(checks);
      const protectedPaths = lines(paths);
      if (configuredChecks.length > 8 || protectedPaths.length > 64) {
        throw new Error('最多设置 8 条固定命令和 64 个固定验收文件。');
      }
      const basePolicy: ExecutionPolicy = {
        enabled,
        imageId: mode === 'host' ? null : (imageId || null),
        timeoutSeconds,
        checks: configuredChecks.map((line, index) => parseCheck(line, `项目验收 ${index + 1}`, mode)),
        protectedPaths,
        postEditCheck: hook.trim() ? parseCheck(hook.trim(), '编辑后检查', mode) : null,
      };
      await onSave(mode === 'host' ? { ...basePolicy, mode: 'host' } : basePolicy);
    } catch (failure) {
      setError(errorMessage(failure));
    } finally {
      setSaving(false);
    }
  }

  return (
    <form className="set-card set-list" onChange={onEdit} onSubmit={(event) => void save(event)} aria-label="执行授权配置">
      <div className="set-mode-tabs" role="radiogroup" aria-label="执行引擎模式">
        <button
          type="button"
          role="radio"
          aria-checked={mode === 'docker'}
          className={`set-mode-tab${mode === 'docker' ? ' active' : ''}`}
          disabled={saving}
          onClick={() => { setMode('docker'); onEdit(); }}
        >
          <Container size={15} aria-hidden />
          <span className="set-mode-tab-body">
            <span className="set-mode-tab-title">Docker 隔离容器</span>
            <span className="set-mode-tab-sub">无网络 Linux 副本，失败不静默降级</span>
          </span>
        </button>
        <button
          type="button"
          role="radio"
          aria-checked={mode === 'host'}
          className={`set-mode-tab${mode === 'host' ? ' active' : ''}`}
          disabled={saving}
          onClick={() => { setMode('host'); onEdit(); }}
        >
          <ShieldCheck size={15} aria-hidden />
          <span className="set-mode-tab-body">
            <span className="set-mode-tab-title">本机受控执行（免 Docker）</span>
            <span className="set-mode-tab-sub">白名单验证自动跑，其余命令需审批</span>
          </span>
        </button>
      </div>

      {mode === 'docker' && !value.environment.available && (
        <p role="status" className="set-callout warn">
          {value.environment.reason ?? '本机 Docker Linux 引擎不可用。'}
        </p>
      )}

      {mode === 'host' && (
        <div className="set-callout info" role="note">
          <div className="set-callout-title">分级权限与凭据隔离说明</div>
          <p className="set-callout-desc">
            固定验收命令及白名单测试与只读命令（pytest、unittest、npm test、typecheck、vitest、cargo test、go test、git status/diff/log）可直接运行并返回真实退出码。
            其他命令（如依赖安装、任意脚本或 Shell）会暂停执行并在对话中弹出审批卡；子进程自动清除本机 API Key 与凭据环境变量，中断结果记为 UNKNOWN 且绝不静默重放。
          </p>
        </div>
      )}

      <label className="set-workspace-consent">
        <input type="checkbox" checked={enabled} onChange={(event) => setEnabled(event.target.checked)} disabled={saving} />
        {mode === 'host' ? '授权本机受控命令执行' : '授权隔离项目执行'}
      </label>

      <div className="set-form-grid">
        {mode === 'docker' ? (
          <Field label="执行镜像" hint="只使用本机已安装且受信任的 Linux 镜像。">
            <Select value={imageId} onChange={(event) => setImageId(event.target.value)} disabled={saving}>
              <option value="">选择执行镜像</option>
              {value.environment.images.map((image) => <option key={image.id} value={image.id}>{image.name}</option>)}
              {imageId && !imageAvailable && <option value={imageId}>此前选定的镜像，当前不可用</option>}
            </Select>
          </Field>
        ) : (
          <Field label="本机执行环境" hint="自动隔离 API Key 与凭据环境变量，优先使用工作区 .venv。">
            <TextInput
              readOnly
              value={`已就绪（${value.hostEnvironment?.pythonExecutable ?? 'CPython'} / 分级审批）`}
              aria-label="本机执行环境"
            />
          </Field>
        )}
        <Field label="命令时限（秒）">
          <TextInput type="number" min={1} max={120} step={1} required value={timeout}
            onChange={(event) => setTimeoutValue(event.target.value)} disabled={saving} />
        </Field>
      </div>

      <Field
        label="固定验收命令"
        hint={mode === 'host'
          ? '每行一项，支持直接填命令或 JSON 参数数组；下方可一键添加常用验证预设。'
          : '每行一项。可填命令、JSON 参数数组，或含 name 和 argv 的 JSON 对象。'}
      >
        <textarea className="set-input set-textarea" rows={4} value={checks} disabled={saving}
          placeholder={'["python","-m","pytest","-q"]'} onChange={(event) => setChecks(event.target.value)} />
      </Field>

      {mode === 'host' && (
        <div className="set-presets" aria-label="常用验证预设">
          {HOST_CHECK_PRESETS.map((preset) => (
            <button key={preset.label} type="button" className="button set-preset-btn" disabled={saving}
              onClick={() => appendPreset(preset.check)}>
              + {preset.label}
            </button>
          ))}
        </div>
      )}

      <Field label="固定验收文件" hint="每行一个项目相对文件路径。启用时保存实际字节，并禁止 Agent 修改这些文件。">
        <textarea className="set-input set-textarea" rows={3} value={paths} disabled={saving}
          placeholder="tests/test_calculator.py" onChange={(event) => setPaths(event.target.value)} />
      </Field>
      <Field label="编辑后检查（可选）" hint="文件写入后运行一条轻量命令，最多 10 秒。">
        <TextInput value={hook} disabled={saving} placeholder={'["python","-m","compileall","src"]'}
          onChange={(event) => setHook(event.target.value)} />
      </Field>
      {error && <p className="set-test-result fail" role="alert">{error}</p>}
      <div className="set-form-actions set-actions-top">
        <button className="button primary" disabled={!canSave}>保存执行授权</button>
      </div>
    </form>
  );
}
