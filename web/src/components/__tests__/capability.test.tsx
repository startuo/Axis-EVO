import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import { cleanup, fireEvent, render, screen, waitFor } from '@testing-library/react';
import type { Item, ServerEvent, Session, Settings, Workspace } from '@axis/protocol';
import { CapabilityRequestCard, resolveCapabilityRejection } from '../CapabilityRequestCard';
import { CapabilityStrip } from '../CapabilityStrip';
import { Composer, createComposerDrafts } from '../Composer';
import { MessageView } from '../MessageView';
import { ToastProvider } from '../Toasts';
import { ToolActivityGroup } from '../ToolActivityGroup';
import { TooltipProvider } from '../ui/tooltip';
import { HttpAxisClient } from '../../lib/httpAxisClient';
import { ConversationProjection } from '../../lib/httpAxisProjection';
import { EvolutionSection } from '../../views/settings/sections/EvolutionSection';
import { ThreadDialog } from '../../views/work/ThreadDialog';

type RequestHandler = (params: Record<string, unknown>) => unknown;

const { mockSocket } = vi.hoisted(() => {
  const listeners = new Set<(event: ServerEvent) => void>();
  const handlers = new Map<string, RequestHandler>();
  const requests: Array<{ method: string; params: Record<string, unknown> }> = [];
  const socket = {
    status: 'open' as const,
    onStatus: null as ((status: 'connecting' | 'open' | 'closed') => void) | null,
    connect: vi.fn(),
    close: vi.fn(),
    subscribe(listener: (event: ServerEvent) => void) {
      listeners.add(listener);
      return () => { listeners.delete(listener); };
    },
    request: vi.fn(async (method: string, params: Record<string, unknown> = {}) => {
      requests.push({ method, params });
      const handler = handlers.get(method);
      if (handler) return handler(params);
      return {};
    }),
    on(method: string, handler: RequestHandler) {
      handlers.set(method, handler);
    },
    emit(event: ServerEvent) {
      for (const listener of [...listeners]) listener(event);
    },
    requests,
    reset() {
      listeners.clear();
      handlers.clear();
      requests.length = 0;
      socket.request.mockClear();
    },
  };
  return { mockSocket: socket };
});

vi.mock('../../lib/socket', () => ({ socket: mockSocket }));

const WORKSPACE: Workspace = {
  id: 'ws-cap-1',
  name: 'Demo Workspace',
  path: 'demo-workspace',
  mode: 'workspace-write',
  authorizedAt: '2026-12-24T00:00:00Z',
  evolutionPolicy: 'observe',
  webAccess: 'off',
};

const SESSION: Session = {
  id: 'sess-cap-1',
  title: 'Capability Thread',
  workspaceId: WORKSPACE.id,
  workspacePath: WORKSPACE.path,
  mode: 'workspace-write',
  profileId: 'prof-1',
  status: 'idle',
  createdAt: '2026-12-24T00:00:00Z',
  updatedAt: '2026-12-24T00:00:00Z',
};

const SETTINGS: Settings = {
  theme: 'dark',
  defaultMode: 'workspace-write',
  defaultProfileId: 'prof-1',
  evolutionPolicy: 'observe',
  commandRules: [],
  maxTurnSeconds: 900,
  maxToolCalls: 120,
};

function makeItem(overrides: Partial<Item> = {}): Item {
  return {
    id: 'item-1',
    sessionId: SESSION.id,
    seq: 1,
    kind: 'tool_call',
    createdAt: '2026-12-24T00:00:00Z',
    ...overrides,
  };
}

beforeEach(() => {
  mockSocket.reset();
});

afterEach(() => {
  cleanup();
  vi.restoreAllMocks();
});

describe('CapabilityStrip product boundaries', () => {
  it('routes execution chip strictly to settings/execution and never calls workspace.setExecution', async () => {
    mockSocket.on('workspace.execution', () => ({ policy: { enabled: false } }));
    mockSocket.on('skill.list', () => ({
      skills: [{ status: 'active' }, { status: 'active' }, { status: 'archived' }],
    }));
    mockSocket.on('workspace.sources', () => ({
      sources: [
        { kind: 'skills', enabled: true },
        { kind: 'skills', enabled: false },
        { kind: 'knowledge', enabled: true },
      ],
    }));
    mockSocket.on('browser.status', () => ({ running: true, instances: [], bindings: [] }));

    const navigate = vi.fn();
    render(<CapabilityStrip workspace={WORKSPACE} running={false} onNavigate={navigate} />);

    const execBtn = await screen.findByRole('button', { name: /命令执行 未配置/ });
    expect(execBtn).toHaveAttribute('title', '前往设置配置 Docker 执行');
    fireEvent.click(execBtn);

    expect(navigate).toHaveBeenCalledWith('settings', 'execution');
    expect(mockSocket.requests.some((req) => req.method === 'workspace.setExecution')).toBe(false);

    const skillsBtn = await screen.findByRole('button', { name: '技能库 3' });
    fireEvent.click(skillsBtn);
    expect(navigate).toHaveBeenCalledWith('skills');
    expect(document.body.textContent).not.toContain('.codex');
    expect(document.body.textContent).not.toContain('.claude');
  });

  it('displays configured docker or host mode truthfully and still navigates to settings/execution', async () => {
    mockSocket.on('workspace.execution', () => ({ policy: { enabled: true, mode: 'docker' } }));
    const navigate = vi.fn();
    const { rerender } = render(<CapabilityStrip workspace={WORKSPACE} running={false} onNavigate={navigate} />);

    const dockerBtn = await screen.findByRole('button', { name: /命令执行 Docker 容器/ });
    fireEvent.click(dockerBtn);
    expect(navigate).toHaveBeenCalledWith('settings', 'execution');

    mockSocket.on('workspace.execution', () => ({ policy: { enabled: true, mode: 'host' } }));
    rerender(<CapabilityStrip workspace={{ ...WORKSPACE, id: 'ws-cap-2' }} running={false} onNavigate={navigate} />);
    const hostBtn = await screen.findByRole('button', { name: /命令执行 本机受控/ });
    fireEvent.click(hostBtn);
    expect(navigate).toHaveBeenCalledWith('settings', 'execution');
    expect(mockSocket.requests.some((req) => req.method === 'workspace.setExecution')).toBe(false);
  });

  it('requires explicit confirmation before enabling web access and locks the switch while running', async () => {
    mockSocket.on('workspace.setWebPolicy', () => ({ ...WORKSPACE, webAccess: 'public' }));
    const navigate = vi.fn();

    const { rerender } = render(
      <CapabilityStrip workspace={WORKSPACE} running={true} onNavigate={navigate} />,
    );

    const webChip = screen.getByRole('button', { name: '联网 关' });
    fireEvent.click(webChip);
    expect(screen.getByText('本轮结束后可更改授权')).toBeInTheDocument();
    const lockedConfirm = screen.getByRole('button', { name: '确认开启公网只读' });
    expect(lockedConfirm).toBeDisabled();
    expect(mockSocket.requests.some((req) => req.method === 'workspace.setWebPolicy')).toBe(false);

    rerender(<CapabilityStrip workspace={WORKSPACE} running={false} onNavigate={navigate} />);
    const confirmBtn = screen.getByRole('button', { name: '确认开启公网只读' });
    expect(confirmBtn).not.toBeDisabled();
    fireEvent.click(confirmBtn);

    await waitFor(() => {
      expect(mockSocket.requests).toContainEqual({
        method: 'workspace.setWebPolicy',
        params: { workspaceId: WORKSPACE.id, webAccess: 'public' },
      });
    });
    expect(await screen.findByRole('button', { name: '联网 公网只读' })).toBeInTheDocument();
  });

  it('shows browser guidance popover without auto-attaching and mounts inside Composer', async () => {
    mockSocket.on('browser.status', () => ({ running: true, instances: [], bindings: [] }));
    const navigate = vi.fn();
    render(
      <TooltipProvider>
        <Composer
          variant="chat"
          draftKey="cap-draft"
          drafts={createComposerDrafts()}
          running={false}
          mode="workspace-write"
          onModeChange={vi.fn()}
          profiles={[]}
          profileId={null}
          onProfileChange={vi.fn()}
          effort="off"
          onEffortChange={vi.fn()}
          workspaces={[WORKSPACE]}
          workspaceId={WORKSPACE.id}
          onWorkspaceChange={vi.fn()}
          onSend={vi.fn(async () => SESSION.id)}
          onCancel={vi.fn()}
          onNavigate={navigate}
          showCapabilityStrip
        />
      </TooltipProvider>,
    );

    const browserBtn = await screen.findByRole('button', { name: '浏览器 未附加' });
    await waitFor(() => expect(mockSocket.requests.some((req) => req.method === 'browser.status')).toBe(true));
    fireEvent.click(browserBtn);
    expect(screen.getByText('请在 Edge 扩展中将当前标签页附加到本轮。')).toBeInTheDocument();
    fireEvent.click(screen.getByRole('button', { name: '前往浏览器管理' }));
    expect(navigate).toHaveBeenCalledWith('skills');
    expect(mockSocket.requests.some((req) => req.method === 'browser.bind')).toBe(false);
  });

  it('ignores out-of-order async responses after switching workspaces', async () => {
    let resolveSlowExec!: (val: unknown) => void;
    let resolveSlowWeb!: (val: unknown) => void;
    mockSocket.on('workspace.execution', (params) => {
      if (params.workspaceId === 'ws-a') {
        return new Promise((resolve) => { resolveSlowExec = resolve; });
      }
      return { policy: { enabled: false } };
    });
    mockSocket.on('workspace.setWebPolicy', () => new Promise((resolve) => { resolveSlowWeb = resolve; }));

    const wsA: Workspace = { ...WORKSPACE, id: 'ws-a', webAccess: 'off' };
    const wsB: Workspace = { ...WORKSPACE, id: 'ws-b', webAccess: 'off' };
    const { rerender } = render(<CapabilityStrip workspace={wsA} running={false} />);

    fireEvent.click(screen.getByRole('button', { name: '联网 关' }));
    fireEvent.click(screen.getByRole('button', { name: '确认开启公网只读' }));

    rerender(<CapabilityStrip workspace={wsB} running={false} />);
    expect(await screen.findByRole('button', { name: /命令执行 未配置/ })).toBeInTheDocument();
    expect(screen.queryByRole('dialog', { name: '联网检索授权设置' })).not.toBeInTheDocument();

    resolveSlowExec({ policy: { enabled: true, mode: 'docker' } });
    resolveSlowWeb({ ...wsA, webAccess: 'public' });
    await Promise.resolve();
    await Promise.resolve();

    expect(screen.getByRole('button', { name: /命令执行 未配置/ })).toBeInTheDocument();
    expect(screen.getByRole('button', { name: '联网 关' })).toBeInTheDocument();
  });
});

describe('CapabilityRequestCard actions & constraints', () => {
  it('execution rejection card ONLY navigates to settings/execution and never calls setExecution', () => {
    const navigate = vi.fn();
    const call = makeItem({
      tool: 'run_command',
      toolKind: 'shell',
      status: 'rejected',
      error: 'EXECUTION_NOT_AUTHORIZED',
      metadata: {
        capability: 'execution',
        settingsSection: 'execution',
        errorCode: 'EXECUTION_NOT_AUTHORIZED',
      },
    });
    const rejection = resolveCapabilityRejection(call)!;
    expect(rejection.capability).toBe('execution');

    render(
      <CapabilityRequestCard
        rejection={rejection}
        workspaceId={WORKSPACE.id}
        running={false}
        onNavigate={navigate}
      />,
    );

    const buttons = screen.getAllByRole('button');
    expect(buttons).toHaveLength(1);
    expect(buttons[0]).toHaveTextContent('前往设置配置 Docker');
    fireEvent.click(buttons[0]!);
    expect(navigate).toHaveBeenCalledWith('settings', 'execution');
    expect(mockSocket.requests.some((req) => req.method === 'workspace.setExecution')).toBe(false);
  });

  it('web rejection card locks while running, enables public web when idle, and offers retry', async () => {
    mockSocket.on('workspace.setWebPolicy', () => ({ ...WORKSPACE, webAccess: 'public' }));
    const onRetry = vi.fn(async () => undefined);
    const navigate = vi.fn();
    const rejection = resolveCapabilityRejection(
      makeItem({
        kind: 'tool_result',
        status: 'rejected',
        error: 'WEB_ACCESS_DENIED',
        metadata: { capability: 'web', settingsSection: 'permissions', errorCode: 'WEB_ACCESS_DENIED' },
      }),
    )!;

    const { rerender } = render(
      <CapabilityRequestCard
        rejection={rejection}
        workspaceId={WORKSPACE.id}
        running={true}
        onNavigate={navigate}
        onRetryLastUserTurn={onRetry}
      />,
    );

    expect(screen.getByText('本轮结束后可开启')).toBeInTheDocument();
    expect(screen.getByRole('button', { name: '开启公网只读' })).toBeDisabled();

    rerender(
      <CapabilityRequestCard
        rejection={rejection}
        workspaceId={WORKSPACE.id}
        running={false}
        onNavigate={navigate}
        onRetryLastUserTurn={onRetry}
      />,
    );

    fireEvent.click(screen.getByRole('button', { name: '开启公网只读' }));
    await waitFor(() => {
      expect(mockSocket.requests).toContainEqual({
        method: 'workspace.setWebPolicy',
        params: { workspaceId: WORKSPACE.id, webAccess: 'public' },
      });
    });

    expect(await screen.findByText('当前轮已绑定旧策略，新一轮生效。')).toBeInTheDocument();
    const retryBtn = screen.getByRole('button', { name: '以新权限重试上一轮' });
    fireEvent.click(retryBtn);
    await waitFor(() => expect(onRetry).toHaveBeenCalledOnce());
  });

  it('skills rejection card navigates to skills view with zero prefilled paths', () => {
    const navigate = vi.fn();
    const rejection = resolveCapabilityRejection(
      makeItem({
        tool: 'use_skill',
        toolKind: 'skill',
        status: 'rejected',
        error: 'SKILL_SOURCE_DENIED',
      }),
    )!;
    expect(rejection.capability).toBe('skills');

    render(<CapabilityRequestCard rejection={rejection} workspaceId={WORKSPACE.id} onNavigate={navigate} />);
    fireEvent.click(screen.getByRole('button', { name: '前往 Axis 技能库' }));
    expect(navigate).toHaveBeenCalledWith('skills');
  });

  it('resets local webEnabled state and ignores stale setWebPolicy when workspaceId changes', async () => {
    let resolvePending!: (val: unknown) => void;
    mockSocket.on('workspace.setWebPolicy', () => new Promise((resolve) => { resolvePending = resolve; }));
    const rejection = resolveCapabilityRejection(
      makeItem({
        kind: 'tool_result',
        status: 'rejected',
        error: 'WEB_ACCESS_DENIED',
        metadata: { capability: 'web', settingsSection: 'permissions', errorCode: 'WEB_ACCESS_DENIED' },
      }),
    )!;

    const { rerender } = render(
      <CapabilityRequestCard rejection={rejection} workspaceId="ws-old" running={false} />,
    );
    fireEvent.click(screen.getByRole('button', { name: '开启公网只读' }));

    rerender(<CapabilityRequestCard rejection={rejection} workspaceId="ws-new" running={false} />);
    resolvePending({ id: 'ws-old', webAccess: 'public' });
    await Promise.resolve();
    await Promise.resolve();

    expect(screen.getByRole('button', { name: '开启公网只读' })).not.toBeDisabled();
    expect(screen.queryByText('当前轮已绑定旧策略，新一轮生效。')).not.toBeInTheDocument();
  });
});

describe('ToolActivityGroup integration with RichToolResultView and CapabilityRequestCard', () => {
  it('renders specialized rich views for web_search, web_fetch, and run_command and summarizes web actions', () => {
    const searchCall = makeItem({
      id: 'tc-search',
      callId: 'c-search',
      tool: 'web_search',
      toolKind: 'web',
      status: 'success',
      args: { query: 'Axis-Evo architecture' },
      data: {
        query: 'Axis-Evo architecture',
        engine: 'duckduckgo',
        resultCount: 1,
        results: [
          {
            title: 'Axis Docs',
            url: 'https://docs.example.com/axis',
            snippet: 'Local-first workbench guide.',
          },
        ],
        trust: 'UNTRUSTED_WEB_CONTENT',
      },
    });
    const fetchCall = makeItem({
      id: 'tc-fetch',
      callId: 'c-fetch',
      tool: 'web_fetch',
      toolKind: 'web',
      status: 'success',
      args: { url: 'https://docs.example.com/axis' },
      data: {
        url: 'https://docs.example.com/axis',
        finalUrl: 'https://docs.example.com/axis',
        title: 'Axis Guide',
        content: 'Detailed content body',
        totalChars: 21,
        truncated: false,
        trust: 'UNTRUSTED_WEB_CONTENT',
      },
    });
    const cmdCall = makeItem({
      id: 'tc-cmd',
      callId: 'c-cmd',
      tool: 'run_command',
      toolKind: 'shell',
      status: 'success',
      args: { argv: ['pytest', '-q'] },
      exitCode: 0,
      data: {
        argv: ['pytest', '-q'],
        mode: 'docker',
        exitCode: 0,
        stdout: '5 passed in 0.42s',
        trust: 'UNTRUSTED_COMMAND_OUTPUT',
      },
    });

    render(
      <ToolActivityGroup
        entries={[
          { kind: 'tool', id: 'e1', call: searchCall },
          { kind: 'tool', id: 'e2', call: fetchCall },
          { kind: 'tool', id: 'e3', call: cmdCall },
        ]}
      />,
    );

    const groupToggle = screen.getByRole('button', { name: /联网访问 2 次，运行 1 条命令/ });
    fireEvent.click(groupToggle);

    fireEvent.click(screen.getByRole('button', { name: /联网检索/ }));
    expect(screen.getByText('Axis Docs')).toBeInTheDocument();
    expect(screen.getByText('外部不可信材料')).toBeInTheDocument();

    fireEvent.click(screen.getByRole('button', { name: /抓取网页/ }));
    expect(screen.getByText('Axis Guide')).toBeInTheDocument();
    expect(screen.getByRole('button', { name: '展开正文' })).toBeInTheDocument();

    fireEvent.click(screen.getByRole('button', { name: /运行\s*pytest -q/ }));
    expect(screen.getByText('Docker 容器')).toBeInTheDocument();
    expect(screen.getByText('5 passed in 0.42s')).toBeInTheDocument();
  });

  it('falls back to default preformatted output for non-specialized tools', () => {
    const readCall = makeItem({
      id: 'tc-read',
      callId: 'c-read',
      tool: 'read_file',
      toolKind: 'file',
      status: 'success',
      args: { path: 'README.md' },
    });
    const readResult = makeItem({
      id: 'tr-read',
      kind: 'tool_result',
      callId: 'c-read',
      data: { path: 'README.md', content: 'plain fallback body' },
    });

    render(
      <ToolActivityGroup
        entries={[{ kind: 'tool', id: 'e-read', call: readCall, result: readResult }]}
      />,
    );

    fireEvent.click(screen.getByRole('button', { name: /读取/ }));
    expect(screen.getByText(/plain fallback body/)).toBeInTheDocument();
  });

  it('shows CapabilityRequestCard immediately below a rejected tool row without requiring expansion', () => {
    const navigate = vi.fn();
    const rejectedCmd = makeItem({
      id: 'tc-rej',
      callId: 'c-rej',
      tool: 'run_command',
      toolKind: 'shell',
      status: 'rejected',
      error: 'EXECUTION_NOT_AUTHORIZED',
      metadata: {
        capability: 'execution',
        settingsSection: 'execution',
        errorCode: 'EXECUTION_NOT_AUTHORIZED',
      },
    });

    render(
      <ToolActivityGroup
        entries={[{ kind: 'tool', id: 'e-rej', call: rejectedCmd }]}
        capabilityContext={{ workspaceId: WORKSPACE.id, running: false, onNavigate: navigate }}
      />,
    );

    expect(screen.getByText('当前工作区未配置命令执行')).toBeInTheDocument();
    const dockerBtn = screen.getByRole('button', { name: '前往设置配置 Docker' });
    fireEvent.click(dockerBtn);
    expect(navigate).toHaveBeenCalledWith('settings', 'execution');
  });

  it('renders CapabilityRequestCard for standalone rejected tool_result items in MessageView', () => {
    const navigate = vi.fn();
    render(
      <MessageView
        item={makeItem({
          id: 'tr-web-denied',
          kind: 'tool_result',
          status: 'rejected',
          error: 'WEB_ACCESS_DENIED',
          metadata: {
            capability: 'web',
            settingsSection: 'permissions',
            errorCode: 'WEB_ACCESS_DENIED',
          },
        })}
        capabilityContext={{ workspaceId: WORKSPACE.id, running: false, onNavigate: navigate }}
      />,
    );

    expect(screen.getByText('当前工作区未开启公网只读检索')).toBeInTheDocument();
    expect(screen.getByRole('button', { name: '开启公网只读' })).toBeInTheDocument();
  });

  it('surfaces UNKNOWN tool status with amber UNKNOWN badge and auto-expanded group without red exit code', () => {
    const readCall = makeItem({
      id: 'tc-ok',
      callId: 'c-ok',
      tool: 'read_file',
      toolKind: 'file',
      status: 'success',
      args: { path: 'notes.md' },
    });
    const unknownCall = makeItem({
      id: 'tc-unk',
      callId: 'c-unk',
      tool: 'run_command',
      toolKind: 'shell',
      status: 'running',
      exitCode: -1,
      args: { argv: ['pytest'] },
    });
    const unknownResult = makeItem({
      id: 'tr-unk',
      kind: 'tool_result',
      callId: 'c-unk',
      status: 'unknown',
      data: { argv: ['pytest'], mode: 'host', status: 'UNKNOWN', stdout: 'partial output' },
    });

    const { container } = render(
      <ToolActivityGroup
        entries={[
          { kind: 'tool', id: 'e-ok', call: readCall },
          { kind: 'tool', id: 'e-unk', call: unknownCall, result: unknownResult },
        ]}
      />,
    );

    const group = container.querySelector('.act-group');
    expect(group).toHaveClass('has-warn');
    expect(screen.getByRole('button', { name: /已读取 1 个文件，运行 1 条命令/ })).toHaveAttribute('aria-expanded', 'true');
    expect(container.querySelector('.act-exit-unknown')).toHaveTextContent('UNKNOWN');
    expect(container.querySelector('.act-exit-err')).toBeNull();
    expect(screen.getByText('partial output')).toBeInTheDocument();
  });
});

describe('Inline turn feedback and Harness Phase 0 summary', () => {
  it('submits turn.feedback without skillId, prevents duplicate submits, and displays toast', async () => {
    mockSocket.on('turn.feedback', () => ({ ok: true }));

    const items: Item[] = [
      makeItem({ id: 'u1', seq: 1, kind: 'message', role: 'user', text: '总结当前方案' }),
      makeItem({
        id: 'a1',
        seq: 2,
        kind: 'message',
        role: 'assistant',
        text: '这是最终整理好的方案说明。',
        metadata: { turnId: 'turn_feedback_1' },
      }),
    ];

    render(
      <TooltipProvider>
        <ToastProvider>
          <ThreadDialog
            sessionId={SESSION.id}
            session={SESSION}
            conv={{
              items,
              approvals: [],
              loading: false,
              error: null,
              turnRunning: false,
              addOptimistic: vi.fn(),
              nextSeq: () => 3,
            }}
            workspaces={[WORKSPACE]}
            profiles={[]}
            settings={SETTINGS}
            onSessionCreated={vi.fn()}
            onOpenModelSettings={vi.fn()}
            drafts={createComposerDrafts()}
          />
        </ToastProvider>
      </TooltipProvider>,
    );

    const positiveBtn = screen.getByRole('button', { name: '符合预期' });
    const negativeBtn = screen.getByRole('button', { name: '需要改进' });

    fireEvent.click(positiveBtn);
    await waitFor(() => {
      expect(mockSocket.requests).toContainEqual({
        method: 'turn.feedback',
        params: { turnId: 'turn_feedback_1', sessionId: SESSION.id, rating: 'positive' },
      });
    });

    expect(await screen.findByText('已记录反馈，供后续轨迹复盘')).toBeInTheDocument();
    expect(positiveBtn).toBeDisabled();
    expect(negativeBtn).toBeDisabled();
    expect(positiveBtn).toHaveAttribute('aria-pressed', 'true');

    fireEvent.click(negativeBtn);
    expect(mockSocket.requests.filter((req) => req.method === 'turn.feedback')).toHaveLength(1);
  });

  it('guards rapid duplicate clicks and concurrent cross-turn feedback submissions independently', async () => {
    const resolvers = new Map<string, (val: unknown) => void>();
    mockSocket.on('turn.feedback', (params) => new Promise((resolve) => {
      resolvers.set(String(params.turnId), resolve);
    }));

    const items: Item[] = [
      makeItem({ id: 'u1', seq: 1, kind: 'message', role: 'user', text: '第一问' }),
      makeItem({
        id: 'a1',
        seq: 2,
        kind: 'message',
        role: 'assistant',
        text: '第一答',
        metadata: { turnId: 'turn_a' },
      }),
      makeItem({ id: 'u2', seq: 3, kind: 'message', role: 'user', text: '第二问' }),
      makeItem({
        id: 'a2',
        seq: 4,
        kind: 'message',
        role: 'assistant',
        text: '第二答',
        metadata: { turnId: 'turn_b' },
      }),
    ];

    render(
      <TooltipProvider>
        <ToastProvider>
          <ThreadDialog
            sessionId={SESSION.id}
            session={SESSION}
            conv={{
              items,
              approvals: [],
              loading: false,
              error: null,
              turnRunning: false,
              addOptimistic: vi.fn(),
              nextSeq: () => 5,
            }}
            workspaces={[WORKSPACE]}
            profiles={[]}
            settings={SETTINGS}
            onSessionCreated={vi.fn()}
            onOpenModelSettings={vi.fn()}
            drafts={createComposerDrafts()}
          />
        </ToastProvider>
      </TooltipProvider>,
    );

    const posButtons = screen.getAllByRole('button', { name: '符合预期' });
    const negButtons = screen.getAllByRole('button', { name: '需要改进' });

    // Synchronous double-click on turn A (positive + negative in the same tick).
    fireEvent.click(posButtons[0]!);
    fireEvent.click(negButtons[0]!);
    expect(mockSocket.requests.filter((req) => req.method === 'turn.feedback' && req.params.turnId === 'turn_a')).toHaveLength(1);

    // Clicking turn B while turn A is still in-flight must keep turn A disabled too.
    fireEvent.click(negButtons[1]!);
    expect(posButtons[0]).toBeDisabled();
    expect(negButtons[0]).toBeDisabled();
    expect(posButtons[1]).toBeDisabled();
    expect(negButtons[1]).toBeDisabled();

    resolvers.get('turn_a')?.({ ok: true });
    resolvers.get('turn_b')?.({ ok: true });
    await waitFor(() => {
      expect(posButtons[0]).toHaveAttribute('aria-pressed', 'true');
      expect(negButtons[1]).toHaveAttribute('aria-pressed', 'true');
    });
    expect(mockSocket.requests.filter((req) => req.method === 'turn.feedback')).toHaveLength(2);
  });

  it('renders Harness Phase 0 signal summary card in EvolutionSection for pythonWorkspaces and degrades silently on failure', async () => {
    const request = vi.fn(async (method: string) => {
      if (method === 'codex.mode') return { mode: 'AUDIT_ONLY' };
      if (method === 'harness.signals') {
        return {
          sinceDays: 7,
          activeDays: 4,
          totalTurns: 18,
          negativeSignalTurns: 6,
          positiveSignalTurns: 5,
          phase1Gate: {
            minDays: 7,
            minNegativeTurns: 30,
            daysMet: false,
            negativeTurnsMet: false,
            ready: false,
          },
          topRejectionCodes: [
            { code: 'EXECUTION_NOT_AUTHORIZED', count: 3 },
            { code: 'BROWSER_NOT_ATTACHED', count: 2 },
          ],
          topFailedTools: [],
          modelBreakdown: [],
        };
      }
      return {};
    });

    const { rerender } = render(
      <ToastProvider>
        <EvolutionSection
          settings={SETTINGS}
          refreshSettings={vi.fn(async () => SETTINGS)}
          request={request as unknown as Parameters<typeof EvolutionSection>[0]['request']}
          pythonWorkspaces={[WORKSPACE]}
        />
      </ToastProvider>,
    );

    expect(await screen.findByText('Harness 第 0 阶段轨迹积累')).toBeInTheDocument();
    expect(screen.getByText('18')).toBeInTheDocument();
    expect(screen.getByText('4 / 7 天')).toBeInTheDocument();
    expect(screen.getByText('6 / 30 条')).toBeInTheDocument();
    expect(screen.getByText('EXECUTION_NOT_AUTHORIZED')).toBeInTheDocument();
    expect(request).toHaveBeenCalledWith('harness.signals', { days: 7 });

    const failingRequest = vi.fn(async (method: string) => {
      if (method === 'codex.mode') return { mode: 'AUDIT_ONLY' };
      throw new Error('signals unavailable');
    });
    rerender(
      <ToastProvider>
        <EvolutionSection
          settings={SETTINGS}
          refreshSettings={vi.fn(async () => SETTINGS)}
          request={failingRequest as unknown as Parameters<typeof EvolutionSection>[0]['request']}
          pythonWorkspaces={[WORKSPACE]}
        />
      </ToastProvider>,
    );

    await waitFor(() => expect(screen.queryByText('Harness 第 0 阶段轨迹积累')).not.toBeInTheDocument());
  });
});

describe('ConversationProjection & HttpAxisClient contract', () => {
  it('projects web_search as toolKind web and preserves capability metadata, UNKNOWN status, and full data', () => {
    const projection = new ConversationProjection(SESSION);
    projection.apply({
      id: SESSION.id,
      workspaceId: WORKSPACE.id,
      title: SESSION.title,
      turnId: 'turn_proj_1',
      status: 'COMPLETED',
      nextSeq: 5,
      hasMore: false,
      events: [
        {
          id: 'turn_proj_1',
          seq: 1,
          kind: 'turn',
          workspaceId: WORKSPACE.id,
          parentId: SESSION.id,
          createdAt: '2026-12-24T00:00:00Z',
          payload: { prompt: '查资料并运行命令', profile: { id: 'prof-1' } },
        },
        {
          id: 'intent-web',
          seq: 2,
          kind: 'tool_intent',
          workspaceId: WORKSPACE.id,
          parentId: 'turn_proj_1',
          createdAt: '2026-12-24T00:00:01Z',
          payload: { callId: 'c-web', tool: 'web_search', query: 'axis-evo' },
        },
        {
          id: 'res-web',
          seq: 3,
          kind: 'tool_result',
          workspaceId: WORKSPACE.id,
          parentId: 'turn_proj_1',
          createdAt: '2026-12-24T00:00:02Z',
          payload: {
            callId: 'c-web',
            status: 'REJECTED',
            code: 'WEB_ACCESS_DENIED',
            capability: 'web',
            settingsSection: 'permissions',
          },
        },
        {
          id: 'intent-cmd',
          seq: 4,
          kind: 'tool_intent',
          workspaceId: WORKSPACE.id,
          parentId: 'turn_proj_1',
          createdAt: '2026-12-24T00:00:03Z',
          payload: { callId: 'c-cmd', tool: 'run_command', command: 'pytest' },
        },
        {
          id: 'res-cmd',
          seq: 5,
          kind: 'tool_result',
          workspaceId: WORKSPACE.id,
          parentId: 'turn_proj_1',
          createdAt: '2026-12-24T00:00:04Z',
          payload: {
            callId: 'c-cmd',
            status: 'UNKNOWN',
            data: { argv: ['pytest'], mode: 'docker', exitCode: -1, stdout: 'partial', stderr: 'interrupted' },
          },
        },
      ],
    });

    const webItem = projection.items.get('intent-web')!;
    expect(webItem.toolKind).toBe('web');
    expect(webItem.status).toBe('rejected');
    expect(webItem.metadata?.capability).toBe('web');
    expect(webItem.metadata?.settingsSection).toBe('permissions');
    expect(webItem.metadata?.errorCode).toBe('WEB_ACCESS_DENIED');

    const cmdItem = projection.items.get('intent-cmd')!;
    expect(cmdItem.status).toBe('unknown');
    expect(cmdItem.data).toMatchObject({ argv: ['pytest'], mode: 'docker', stderr: 'interrupted' });
  });

  it('routes harness.signals to GET /harness-signals and turn.feedback without skillId', async () => {
    const runtime = (data: unknown) =>
      new Response(JSON.stringify({ schema_version: 1, mode: 'runtime', data }), { status: 200 });

    const seen: Array<{ path: string; method: string; body?: Record<string, unknown> }> = [];
    const fetcher = vi.fn<typeof fetch>(async (input, init) => {
      const path = String(input);
      const method = init?.method ?? 'GET';
      const body = typeof init?.body === 'string' ? JSON.parse(init.body) as Record<string, unknown> : undefined;
      seen.push({ path, method, body });
      if (path === '/api/runtime/session/bootstrap') return runtime({ csrfToken: 'csrf-cap' });
      if (path === '/api/runtime/agent/harness-signals?days=7') {
        return runtime({
          sinceDays: 7,
          activeDays: 2,
          totalTurns: 5,
          negativeSignalTurns: 1,
          phase1Gate: { minDays: 7, minNegativeTurns: 30, daysMet: false, negativeTurnsMet: false, ready: false },
          topRejectionCodes: [],
        });
      }
      if (path === '/api/runtime/agent/turns/turn_abc/feedback') {
        return runtime({ id: 'fb_1' });
      }
      throw new Error(`unexpected request: ${method} ${path}`);
    });

    const client = new HttpAxisClient(fetcher);
    const summary = await client.request<{ totalTurns: number }>('harness.signals', { days: 7 });
    expect(summary.totalTurns).toBe(5);

    await client.request('turn.feedback', { turnId: 'turn_abc', rating: 'negative' });
    const fbCall = seen.find((entry) => entry.path === '/api/runtime/agent/turns/turn_abc/feedback');
    expect(fbCall?.method).toBe('POST');
    expect(fbCall?.body).toMatchObject({ rating: 'negative', scope: 'TASK_ONLY' });
    expect(fbCall?.body).not.toHaveProperty('skillId');
    client.close();
  });
});
