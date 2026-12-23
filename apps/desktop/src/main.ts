import { randomBytes } from 'node:crypto';
import { spawn, type ChildProcess } from 'node:child_process';
import { existsSync, mkdirSync, readFileSync, statSync, writeFileSync } from 'node:fs';
import { delimiter, dirname, join, resolve } from 'node:path';
import { createInterface } from 'node:readline';
import { fileURLToPath } from 'node:url';
import { app, BrowserWindow, dialog, globalShortcut, ipcMain, Menu, nativeImage, screen, shell, Tray, type IpcMainInvokeEvent, type IpcMainEvent } from 'electron';
import {
  DEFAULT_APPEARANCE, resolveActivePrismPalette, sanitizeAppearance,
  type AppearancePreference, type PrismPalette, type ResolvedTheme,
} from '../../../web/src/protocol/appearance';
import type { FrameColors, ThemeSyncPayload, WindowMode } from '../../../web/src/protocol/desktop';

declare const __AXIS_VERSION__: string;

const __filename = fileURLToPath(import.meta.url);
const __dirname = dirname(__filename);

interface PersistedWindowState extends AppearancePreference {
  x?: number;
  y?: number;
  width: number;
  height: number;
  maximized: boolean;
  windowMode: WindowMode;
  sidebarWidth: number;
  sidebarAlwaysOnTop: boolean;
  sidebarEdge: 'left' | 'right';
  minimizeToTray: boolean;
  closeToTray: boolean;
  theme: ResolvedTheme;
  prismPalette: PrismPalette;
}

const DEFAULT_STATE: PersistedWindowState = {
  width: 1360,
  height: 860,
  maximized: false,
  windowMode: 'workbench',
  sidebarWidth: 420,
  sidebarAlwaysOnTop: true,
  sidebarEdge: 'right',
  minimizeToTray: false,
  closeToTray: false,
  ...DEFAULT_APPEARANCE,
  theme: 'dark',
  prismPalette: DEFAULT_APPEARANCE.prismDarkPalette,
};

const READY_RE = /^AXIS_READY (http:\/\/127\.0\.0\.1:([0-9]{1,5})\/#\/agent)$/;
const TITLEBAR_HEIGHT = 44;

let mainWindow: BrowserWindow | null = null;
let splashWindow: BrowserWindow | null = null;
let tray: Tray | null = null;
let runtimeProc: ChildProcess | null = null;
let allowedOrigin = '';
let isQuitting = false;
let frameRevealed = false;
let windowState: PersistedWindowState = { ...DEFAULT_STATE };
let stateFilePath = '';
let saveStateTimer: ReturnType<typeof setTimeout> | null = null;
let activeRepoRoot = '';
let activeStateDir = '';
let handlingRuntimeCrash = false;
let refreshTray = () => {};
let reviewer = '';
const shortcut = 'CommandOrControl+Alt+A';
const clampWidth = (width: number) => Math.max(360, Math.min(560, Math.round(width)));

function resolveRepoRoot(): string {
  const resourcesRoot = join(process.resourcesPath, 'app-backend');
  if (app.isPackaged && existsSync(join(resourcesRoot, 'examples', 'windows_preview.py'))) {
    return resourcesRoot;
  }
  // 开发态：dist/main.mjs -> apps/desktop/dist -> repoRoot
  const devRoot = resolve(__dirname, '../../..');
  if (existsSync(join(devRoot, 'examples', 'windows_preview.py'))) {
    return devRoot;
  }
  if (existsSync(join(resourcesRoot, 'examples', 'windows_preview.py'))) {
    return resourcesRoot;
  }
  return devRoot;
}

function resolveStateDir(): string {
  if (process.env.AXIS_STATE_DIR) {
    return resolve(process.env.AXIS_STATE_DIR);
  }
  const localAppData = process.env.LOCALAPPDATA || app.getPath('appData');
  return join(localAppData, 'Axis-Evo', 'Preview');
}

function resolvePythonExecutable(repoRoot: string): string {
  if (process.env.AXIS_PYTHON && existsSync(process.env.AXIS_PYTHON)) {
    return process.env.AXIS_PYTHON;
  }
  const candidates = [
    join(process.resourcesPath, 'runtime', 'python.exe'),
    join(repoRoot, 'runtime', 'python.exe'),
    join(repoRoot, '.local', 'm8.6', 'venv', 'Scripts', 'python.exe'),
    join(repoRoot, '.venv', 'Scripts', 'python.exe'),
    join(repoRoot, 'venv', 'Scripts', 'python.exe'),
  ];
  for (const candidate of candidates) {
    if (existsSync(candidate)) return candidate;
  }
  return 'python';
}

function resolveIconPath(repoRoot: string): string {
  const candidates = [
    join(__dirname.replace('app.asar', 'app.asar.unpacked'), 'axis.ico'),
    join(process.resourcesPath, 'axis.ico'),
    join(__dirname, 'axis.ico'),
    join(repoRoot, 'web', 'public', 'favicon.ico'),
  ];
  return candidates.find((p) => existsSync(p)) ?? candidates[0];
}

function windowAppearance(value: Partial<PersistedWindowState>, previous?: AppearancePreference) {
  const preference = sanitizeAppearance(value, previous);
  const theme: ResolvedTheme = preference.themeMode === 'system'
    ? value.theme === 'light' ? 'light' : 'dark'
    : preference.themeMode;
  return { ...preference, theme, prismPalette: resolveActivePrismPalette(preference, theme) };
}

function loadWindowState(filePath: string): PersistedWindowState {
  try {
    if (!existsSync(filePath)) return { ...DEFAULT_STATE };
    const raw = readFileSync(filePath, 'utf-8').replace(/^\uFEFF/, '');
    const parsed = JSON.parse(raw) as Partial<PersistedWindowState>;
    return {
      ...DEFAULT_STATE,
      ...parsed,
      ...windowAppearance(parsed),
      windowMode: parsed.windowMode === 'sidebar' ? 'sidebar' : 'workbench',
      sidebarWidth: Number.isFinite(parsed.sidebarWidth) ? clampWidth(parsed.sidebarWidth!) : 420,
      sidebarAlwaysOnTop: parsed.sidebarAlwaysOnTop !== false,
      sidebarEdge: parsed.sidebarEdge === 'left' ? 'left' : 'right',
      width: typeof parsed.width === 'number' && parsed.width >= 900 ? parsed.width : DEFAULT_STATE.width,
      height: typeof parsed.height === 'number' && parsed.height >= 600 ? parsed.height : DEFAULT_STATE.height,
    };
  } catch {
    return { ...DEFAULT_STATE };
  }
}

function sanitizeWindowBounds(state: PersistedWindowState): { x?: number; y?: number; width: number; height: number } {
  const displays = screen.getAllDisplays();
  const primary = screen.getPrimaryDisplay().workArea;
  const area = Number.isFinite(state.x) && Number.isFinite(state.y)
    ? screen.getDisplayMatching({ x: state.x!, y: state.y!, width: state.width, height: state.height }).workArea : primary;
  const maxW = Math.max(920, area.width);
  const maxH = Math.max(600, area.height);
  const width = Math.min(Math.max(920, state.width), maxW);
  const height = Math.min(Math.max(600, state.height), maxH);

  if (typeof state.x !== 'number' || typeof state.y !== 'number' || !Number.isFinite(state.x) || !Number.isFinite(state.y)) {
    return { width, height };
  }

  const visibleOnAnyDisplay = displays.some(({ workArea }) => {
    const overlapX = Math.min(state.x! + width, workArea.x + workArea.width) - Math.max(state.x!, workArea.x);
    const overlapY = Math.min(state.y! + height, workArea.y + workArea.height) - Math.max(state.y!, workArea.y);
    return overlapX >= 160 && overlapY >= 80;
  });

  if (!visibleOnAnyDisplay) {
    return { width, height };
  }
  return { x: state.x, y: state.y, width, height };
}

function saveWindowState(): void {
  if (saveStateTimer) {
    clearTimeout(saveStateTimer);
    saveStateTimer = null;
  }
  if (!stateFilePath) return;
  try {
    if (mainWindow && !mainWindow.isDestroyed() && !mainWindow.isMinimized() && windowState.windowMode === 'workbench') {
      windowState.maximized = mainWindow.isMaximized();
      const bounds = windowState.maximized ? mainWindow.getNormalBounds() : mainWindow.getBounds();
      windowState.x = bounds.x;
      windowState.y = bounds.y;
      windowState.width = bounds.width;
      windowState.height = bounds.height;
    }
    mkdirSync(dirname(stateFilePath), { recursive: true });
    writeFileSync(stateFilePath, JSON.stringify(windowState, null, 2), 'utf-8');
  } catch {
    // 忽略窗口状态持久化偶发 I/O 失败
  }
}

// At fractional Windows scaling the DIP round-trip can grow a window by one
// pixel on every restore. Compensate the measured error once, never in a loop.
function place(win: BrowserWindow, box: Electron.Rectangle, sidebar = false) {
  win.setBounds(box);
  const actual = sidebar ? win.getContentBounds() : win.getBounds();
  const corrected = { ...box };
  let adjust = false;
  for (const key of ['x', 'y', 'width', 'height'] as const) {
    const delta = box[key] - actual[key];
    if (Math.abs(delta) === 1) {
      corrected[key] += delta;
      adjust = true;
    }
  }
  if (adjust) win.setBounds(corrected);
}

function dock(win: BrowserWindow, area = screen.getDisplayMatching(win.getBounds()).workArea) {
  const width = windowState.sidebarWidth;
  const x = windowState.sidebarEdge === 'left' ? area.x : area.x + area.width - width;
  // The native left resize frame can add two DIP to the outer rectangle on Windows.
  const box = win.getContentBounds();
  if (box.x !== x || box.y !== area.y || box.width !== width || box.height !== area.height) {
    place(win, { x, y: area.y, width, height: area.height }, true);
  }
}

function syncMode(win: BrowserWindow) {
  const { windowMode, sidebarAlwaysOnTop } = windowState;
  win.setAlwaysOnTop(windowMode === 'sidebar' && sidebarAlwaysOnTop, 'floating');
  win.webContents.send('axis:mode:change', windowMode, sidebarAlwaysOnTop);
  refreshTray();
  saveWindowState();
}

function switchMode(win: BrowserWindow, mode: WindowMode, initial = false) {
  if (win.isMinimized()) win.restore();
  if (!initial && windowState.windowMode === mode) return;
  if (!initial) saveWindowState();
  const area = screen.getDisplayMatching(win.getBounds()).workArea;
  if (mode === 'sidebar') {
    if (win.isMaximized()) win.unmaximize();
    win.setMaximizable(false);
    win.setMinimumSize(360, 240);
    windowState.windowMode = mode;
    dock(win, area);
  } else {
    windowState.windowMode = mode;
    win.setMaximizable(true);
    win.setMinimumSize(920, 600);
    const normal = sanitizeWindowBounds(windowState);
    if (normal.x !== undefined && normal.y !== undefined) {
      place(win, { ...normal, x: normal.x, y: normal.y });
    } else {
      win.setBounds(normal);
      win.center();
    }
    if (windowState.maximized) win.maximize();
  }
  syncMode(win);
}

function setupCompanion(win: BrowserWindow) {
  if (windowState.windowMode === 'sidebar') switchMode(win, 'sidebar', true);
  // Proof is private to the main process and this runtime. Never hand it to preload.
  win.webContents.session.webRequest.onBeforeSendHeaders((details, done) => {
    if (reviewer && windowState.windowMode === 'sidebar' && details.method === 'POST'
        && details.webContentsId === win.webContents.id && details.frame === win.webContents.mainFrame
        && isAllowedLocalUrl(details.url) && isAllowedLocalUrl(details.frame.url)
        && /^\/api\/runtime\/agent\/workspaces\/workspace_[a-f0-9]{32}\/turns\/turn_[a-f0-9]{32}\/dispatch-decision$/.test(new URL(details.url).pathname)) {
      details.requestHeaders['X-Axis-Reviewer'] = reviewer;
    }
    done({ requestHeaders: details.requestHeaders });
  });
  const refit = () => {
    if (!win.isDestroyed() && !win.isMinimized() && windowState.windowMode === 'sidebar') dock(win);
  };
  screen.on('display-metrics-changed', refit);
  screen.on('display-removed', refit);
  win.on('closed', () => {
    screen.off('display-metrics-changed', refit);
    screen.off('display-removed', refit);
  });
  win.on('resize', () => {
    if (windowState.windowMode === 'sidebar' && !win.isMinimized()) {
      windowState.sidebarWidth = clampWidth(win.getContentBounds().width);
    }
    scheduleSaveWindowState();
  });
  win.on('move', scheduleSaveWindowState);
  try {
    globalShortcut.register(shortcut, () => {
      if (windowState.windowMode === 'sidebar' && win.isVisible() && win.isFocused()) {
        win.webContents.send('axis:lock-thesis');
        win.hide();
      } else {
        switchMode(win, 'sidebar');
        win.show();
        win.focus();
      }
    });
  } catch { /* Reserved shortcuts leave the tray and title bar available. */ }
}

function scheduleSaveWindowState(): void {
  if (saveStateTimer) clearTimeout(saveStateTimer);
  saveStateTimer = setTimeout(() => {
    saveStateTimer = null;
    if (mainWindow && !mainWindow.isDestroyed() && !mainWindow.isMinimized() && windowState.windowMode === 'sidebar') {
      dock(mainWindow);
    }
    saveWindowState();
  }, 260);
}

function paletteFor(payload: Pick<ThemeSyncPayload, 'theme' | 'uiStyle' | 'prismPalette' | 'bg' | 'fg'>): {
  background: string;
  overlayColor: string;
  symbolColor: string;
} {
  const isLight = payload.theme === 'light';
  const prism = payload.uiStyle === 'obsidian-prism';
  let background = isLight ? '#faf9f5' : '#111110';
  let symbolColor = isLight ? '#1c1b18' : '#f4f3ef';

  if (prism) {
    switch (payload.prismPalette) {
      case 'obsidian':
        background = '#0e0e11';
        symbolColor = '#f1f5fc';
        break;
      case 'warm':
        background = '#141413';
        symbolColor = '#f5f2eb';
        break;
      case 'crystal':
        background = '#f4f7fb';
        symbolColor = '#0f172a';
        break;
      case 'alabaster':
        background = '#f6f4ee';
        symbolColor = '#1c1b18';
        break;
      default:
        background = isLight ? '#f4f7fb' : '#0e0e11';
        symbolColor = isLight ? '#0f172a' : '#f1f5fc';
        break;
    }
  }

  if (payload.bg && /^#[0-9a-fA-F]{6}$/.test(payload.bg)) {
    background = payload.bg;
  }
  if (payload.fg && /^#[0-9a-fA-F]{6}$/.test(payload.fg)) {
    symbolColor = payload.fg;
  }

  // 使用透明覆盖层让 Windows 原生最小化/最大化/关闭图标无缝融入原版顶栏与背景画布
  return {
    background,
    overlayColor: '#00000000',
    symbolColor,
  };
}

function applyWindowTheme(win: BrowserWindow, payload: ThemeSyncPayload): void {
  const palette = paletteFor(payload);
  win.setBackgroundColor(palette.background);
  if (process.platform === 'win32' || process.platform === 'linux') {
    try {
      win.setTitleBarOverlay({
        color: palette.overlayColor,
        symbolColor: palette.symbolColor,
        height: TITLEBAR_HEIGHT,
      });
    } catch {
      // 回退到实色覆盖
      try {
        win.setTitleBarOverlay({
          color: palette.background,
          symbolColor: palette.symbolColor,
          height: TITLEBAR_HEIGHT,
        });
      } catch {
        // 某些环境不支持 overlay 时静默跳过
      }
    }
  }
}

function updateSplashStage(step: number, label: string): void {
  if (!splashWindow || splashWindow.isDestroyed()) return;
  const safeLabel = JSON.stringify(label);
  void splashWindow.webContents
    .executeJavaScript(`window.__axisSplash && window.__axisSplash.setStage(${step}, ${safeLabel});`)
    .catch(() => {});
}

function showSplashError(message: string): void {
  if (!splashWindow || splashWindow.isDestroyed()) return;
  const safe = JSON.stringify(message);
  void splashWindow.webContents
    .executeJavaScript(`window.__axisSplash && window.__axisSplash.showError(${safe});`)
    .catch(() => {});
}

function createSplashWindow(repoRoot: string): BrowserWindow {
  const win = new BrowserWindow({
    width: 480,
    height: 320,
    frame: false,
    transparent: true,
    resizable: false,
    movable: true,
    center: true,
    show: true,
    icon: resolveIconPath(repoRoot),
    webPreferences: {
      contextIsolation: true,
      nodeIntegration: false,
    },
  });
  void win.loadFile(join(__dirname, 'splash.html'), {
    query: {
      theme: windowState.theme,
      uiStyle: windowState.uiStyle || 'default',
      version: __AXIS_VERSION__,
    },
  });
  return win;
}

function revealMainWindow(): void {
  if (frameRevealed) return;
  frameRevealed = true;
  const win = mainWindow;
  setTimeout(() => {
    if (win && !win.isDestroyed()) {
      if (windowState.windowMode === 'workbench' && windowState.maximized) {
        win.maximize();
      }
      win.show();
      win.focus();
    }
    if (splashWindow && !splashWindow.isDestroyed()) {
      splashWindow.close();
      splashWindow = null;
    }
  }, 160);
}

function isAllowedLocalUrl(raw: string): boolean {
  if (!allowedOrigin) return false;
  try {
    const parsed = new URL(raw);
    return parsed.origin === allowedOrigin;
  } catch {
    return false;
  }
}

function startPythonRuntime(repoRoot: string, stateDir: string): Promise<string> {
  if (process.env.AXIS_BACKEND_URL) {
    return Promise.resolve(process.env.AXIS_BACKEND_URL);
  }

  return new Promise((resolveUrl, rejectUrl) => {
    mkdirSync(stateDir, { recursive: true });
    const pythonExe = resolvePythonExecutable(repoRoot);
    // Keep Python bytecode out of the installer-owned application tree.
    const args = ['-B', '-u', '-m', 'examples.windows_preview', stateDir,
      '--installed-version', __AXIS_VERSION__, '--installer-format', 'sfx'];
    if (process.env.AXIS_FEED_URL) {
      args.push('--feed-url', process.env.AXIS_FEED_URL);
    }

    const pyPaths = [join(repoRoot, 'src'), repoRoot];
    if (process.env.PYTHONPATH) pyPaths.push(process.env.PYTHONPATH);
    reviewer = randomBytes(32).toString('hex');
    const env: NodeJS.ProcessEnv = {
      ...process.env,
      AXIS_SIDEBAR_REVIEWER: reviewer,
      PYTHONUNBUFFERED: '1',
      PYTHONUTF8: '1',
      PYTHONPATH: pyPaths.join(delimiter),
    };

    const child = spawn(pythonExe, args, {
      cwd: repoRoot,
      env,
      stdio: ['pipe', 'pipe', 'pipe'],
      windowsHide: true,
    });
    runtimeProc = child;

    let settled = false;
    let stderrTail = '';
    const timeout = setTimeout(() => {
      if (!settled) {
        settled = true;
        rejectUrl(new Error('本地 Axis-Evo Python 运行时启动超时（45 秒）。'));
      }
    }, 45_000);

    const rl = createInterface({ input: child.stdout });
    rl.on('line', (line) => {
      const trimmed = line.trim();
      if (trimmed === 'AXIS_STAGE MEMORY') {
        updateSplashStage(2, '初始化本地记忆与工作区存储');
      } else if (trimmed === 'AXIS_STAGE RUNTIME') {
        updateSplashStage(3, '启动 Axis 运行时与模型通道');
      } else {
        const match = READY_RE.exec(trimmed);
        if (match && !settled) {
          settled = true;
          clearTimeout(timeout);
          updateSplashStage(4, '载入 Axis-Evo 工作台');
          resolveUrl(match[1]);
        }
      }
    });

    child.stderr.on('data', (chunk: Buffer) => {
      stderrTail = (stderrTail + chunk.toString('utf-8')).slice(-2000);
    });

    child.once('error', (err) => {
      if (!settled) {
        settled = true;
        clearTimeout(timeout);
        rejectUrl(new Error(`无法启动 Python 运行时 (${pythonExe}): ${err.message}`));
      }
    });

    child.once('exit', (code) => {
      if (!settled) {
        settled = true;
        clearTimeout(timeout);
        rejectUrl(new Error(`Axis-Evo 后端提前退出 (code=${code ?? 'null'})。${stderrTail.trim()}`));
      } else if (!isQuitting && runtimeProc === child) {
        runtimeProc = null;
        console.error('Axis-Evo Python runtime exited unexpectedly:', code, stderrTail);
        void handleUnexpectedRuntimeExit(code, stderrTail);
      }
    });
  });
}

async function handleUnexpectedRuntimeExit(code: number | null, stderrTail: string): Promise<void> {
  if (handlingRuntimeCrash || isQuitting) return;
  handlingRuntimeCrash = true;
  try {
    const win = mainWindow && !mainWindow.isDestroyed() ? mainWindow : undefined;
    const detail = stderrTail.trim().slice(-600);
    const { response } = await dialog.showMessageBox(win!, {
      type: 'error',
      title: 'Axis-Evo 本地运行时已停止',
      message: `本地 Axis-Evo 后端进程意外退出（退出码 ${code ?? '未知'}）。`,
      detail: detail || '可尝试重新启动本地运行时并恢复工作台，或退出应用。',
      buttons: ['重新启动运行时', '退出 Axis-Evo'],
      defaultId: 0,
      cancelId: 1,
    });
    if (response === 0 && activeRepoRoot && activeStateDir) {
      const nextUrl = await startPythonRuntime(activeRepoRoot, activeStateDir);
      allowedOrigin = new URL(nextUrl).origin;
      if (mainWindow && !mainWindow.isDestroyed()) {
        await mainWindow.loadURL(nextUrl);
      }
    } else {
      isQuitting = true;
      app.quit();
    }
  } catch (err) {
    console.error('Failed to restart Axis-Evo Python runtime:', err);
    isQuitting = true;
    app.quit();
  } finally {
    handlingRuntimeCrash = false;
  }
}

function stopPythonRuntime(event: Electron.Event): void {
  const proc = runtimeProc;
  runtimeProc = null;
  if (!proc || proc.killed || proc.exitCode !== null) return;
  // Keep Electron alive until the runtime has revoked the capability on disk.
  event.preventDefault();
  proc.once('exit', () => app.quit());
  try {
    // 关闭 stdin 写端触发 examples/agent_workspace.py 的 stop_on_host_exit 优雅停机
    proc.stdin?.end();
  } catch {
    // ignore
  }
  setTimeout(() => {
    try {
      if (proc.exitCode === null) proc.kill();
    } catch {
      // ignore
    }
  }, 2500);
}

function setupTray(win: BrowserWindow, repoRoot: string): void {
  const buildMenu = () =>
    Menu.buildFromTemplate([
      {
        label: '打开 Axis-Evo',
        click: () => {
          win.show();
          if (win.isMinimized()) win.restore();
          win.focus();
        },
      },
      { type: 'separator' },
      {
        label: windowState.windowMode === 'sidebar' ? '切换到完整工作台' : '切换到侧边栏模式',
        click: () => {
          switchMode(win, windowState.windowMode === 'sidebar' ? 'workbench' : 'sidebar');
          win.show();
          win.focus();
        },
      },
      {
        label: '侧边栏置顶',
        type: 'checkbox',
        checked: windowState.sidebarAlwaysOnTop,
        click: item => { windowState.sidebarAlwaysOnTop = item.checked; syncMode(win); },
      },
      { type: 'separator' },
      {
        label: '最小化时收进托盘',
        type: 'checkbox',
        checked: windowState.minimizeToTray,
        click: (item) => {
          windowState.minimizeToTray = item.checked;
          saveWindowState();
        },
      },
      {
        label: '关闭窗口时收进托盘',
        type: 'checkbox',
        checked: windowState.closeToTray,
        click: (item) => {
          windowState.closeToTray = item.checked;
          saveWindowState();
        },
      },
      { type: 'separator' },
      {
        label: '退出 Axis-Evo',
        click: () => {
          isQuitting = true;
          app.quit();
        },
      },
    ]);

  try {
    const unpackedPng = join(__dirname.replace('app.asar', 'app.asar.unpacked'), 'axis-mark-light.png');
    const pngIcon = existsSync(unpackedPng) ? unpackedPng : join(__dirname, 'axis-mark-light.png');
    const source = existsSync(pngIcon) ? pngIcon : resolveIconPath(repoRoot);
    if (!existsSync(source)) return;
    const img = nativeImage.createFromPath(source).resize({ width: 16, height: 16 });
    if (img.isEmpty()) return;
    tray = new Tray(img);
    tray.setToolTip('Axis-Evo');
    refreshTray = () => tray?.setContextMenu(buildMenu());
    refreshTray();
    tray.on('double-click', () => {
      win.show();
      if (win.isMinimized()) win.restore();
      win.focus();
    });
  } catch {
    // 无托盘环境不阻断主窗口
  }
}

async function bootstrap(): Promise<void> {
  Menu.setApplicationMenu(null);
  const repoRoot = resolveRepoRoot();
  const stateDir = resolveStateDir();
  activeRepoRoot = repoRoot;
  activeStateDir = stateDir;
  stateFilePath = join(stateDir, 'electron-window.json');
  windowState = loadWindowState(stateFilePath);

  splashWindow = createSplashWindow(repoRoot);
  updateSplashStage(1, '正在启动本地运行时');

  const smokeSplash = process.env.AXIS_SMOKE_SPLASH_CAPTURE;
  if (smokeSplash && splashWindow && !splashWindow.isDestroyed()) {
    await new Promise((r) => setTimeout(r, 700));
    try {
      if (splashWindow && !splashWindow.isDestroyed()) {
        const img = await splashWindow.webContents.capturePage();
        writeFileSync(smokeSplash, img.toPNG());
      }
    } catch {
      // ignore
    }
  }

  let workbenchUrl: string;
  try {
    workbenchUrl = await startPythonRuntime(repoRoot, stateDir);
  } catch (err) {
    const message = err instanceof Error ? err.message : String(err);
    showSplashError(message);
    console.error('Axis-Evo runtime startup failed:', message);
    // 自动化烟测场景 3.5s 退出防止挂起；普通交互态保留启动窗供用户复制报错或手动关闭
    if (process.env.AXIS_SMOKE_CAPTURE || process.env.AXIS_SMOKE_SPLASH_CAPTURE) {
      setTimeout(() => {
        isQuitting = true;
        app.quit();
      }, 3500);
    }
    return;
  }

  const parsedUrl = new URL(workbenchUrl);
  allowedOrigin = parsedUrl.origin;

  const smokeHash = process.env.AXIS_SMOKE_HASH;
  const targetUrl = smokeHash ? `${parsedUrl.origin}/${smokeHash.startsWith('#') ? smokeHash : '#' + smokeHash}` : workbenchUrl;

  const initialPalette = paletteFor(windowState);
  const safeBounds = sanitizeWindowBounds(windowState);
  const win = new BrowserWindow({
    x: safeBounds.x,
    y: safeBounds.y,
    width: safeBounds.width,
    height: safeBounds.height,
    minWidth: 920,
    minHeight: 600,
    show: false,
    backgroundColor: initialPalette.background,
    icon: resolveIconPath(repoRoot),
    title: 'Axis-Evo',
    titleBarStyle: 'hidden',
    ...(process.platform !== 'darwin'
      ? {
          titleBarOverlay: {
            color: initialPalette.overlayColor,
            symbolColor: initialPalette.symbolColor,
            height: TITLEBAR_HEIGHT,
          },
        }
      : { trafficLightPosition: { x: 14, y: 14 } }),
    webPreferences: {
      preload: join(__dirname, 'preload.cjs'),
      contextIsolation: true,
      nodeIntegration: false,
      sandbox: false,
    },
  });
  mainWindow = win;

  win.webContents.on('dom-ready', () => {
    void win.webContents
      .executeJavaScript(
        `(() => {
          document.documentElement.dataset.desktopFrame = 'electron';
          document.documentElement.dataset.desktopPlatform = ${JSON.stringify(process.platform)};
        })();`,
      )
      .catch(() => {});
  });

  // 安全边界：仅允许加载本机回环源；外链统一交由系统默认浏览器打开
  win.webContents.setWindowOpenHandler(({ url }) => {
    if (isAllowedLocalUrl(url)) {
      void win.loadURL(url);
    } else if (url.startsWith('https://')) {
      void shell.openExternal(url);
    }
    return { action: 'deny' };
  });

  win.webContents.on('will-navigate', (event, url) => {
    if (isAllowedLocalUrl(url)) return;
    event.preventDefault();
    if (url.startsWith('https://')) {
      void shell.openExternal(url);
    }
  });

  win.on('minimize', () => {
    if (windowState.minimizeToTray) {
      win.webContents.send('axis:lock-thesis');
      win.hide();
    }
  });

  setupCompanion(win);

  win.on('close', (event) => {
    saveWindowState();
    if (!isQuitting && windowState.closeToTray) {
      event.preventDefault();
      win.webContents.send('axis:lock-thesis');
      win.hide();
    }
  });

  // 兜底揭示：若前端 4 秒内未发 axis:frame:ready（如错误页），依然揭示窗口
  win.once('ready-to-show', () => {
    setTimeout(() => revealMainWindow(), 1200);
  });

  setupTray(win, repoRoot);
  await win.loadURL(targetUrl);

  // 本地视觉自检截图钩子（不影响正常启动流程）
  const smokeCapture = process.env.AXIS_SMOKE_CAPTURE;
  if (smokeCapture) {
    const delayMs = Number(process.env.AXIS_SMOKE_DELAY_MS || '2600');
    setTimeout(async () => {
      try {
        if (!win.isDestroyed()) {
          const image = await win.webContents.capturePage();
          writeFileSync(smokeCapture, image.toPNG());
        }
      } finally {
        isQuitting = true;
        app.quit();
      }
    }, delayMs);
  }
}

function isWorkbenchFrame(event: IpcMainEvent | IpcMainInvokeEvent): boolean {
  if (!mainWindow || mainWindow.isDestroyed()) return false;
  const frame = event.senderFrame;
  return !!frame && event.sender === mainWindow.webContents && frame === event.sender.mainFrame && isAllowedLocalUrl(frame.url);
}

function registerIpc(): void {
  ipcMain.handle('axis:mode:get', event => isWorkbenchFrame(event) ? windowState.windowMode : undefined);
  ipcMain.handle('axis:pin:get', event => isWorkbenchFrame(event) ? windowState.sidebarAlwaysOnTop : undefined);
  ipcMain.handle('axis:mode:set', (event, mode) => {
    if (isWorkbenchFrame(event) && (mode === 'sidebar' || mode === 'workbench')) switchMode(mainWindow!, mode);
  });
  ipcMain.handle('axis:pin:set', (event, pinned) => {
    if (!isWorkbenchFrame(event) || typeof pinned !== 'boolean') return;
    windowState.sidebarAlwaysOnTop = pinned;
    syncMode(mainWindow!);
  });
  // A runtime restart navigates the same window to a new origin. Preload needs the
  // current in-memory preferences before the first synchronous head script runs.
  ipcMain.on('axis:theme:initial', event => {
    event.returnValue = isWorkbenchFrame(event) ? sanitizeAppearance(windowState) : undefined;
  });

  ipcMain.on('axis:theme:sync', (event, payload: ThemeSyncPayload) => {
    if (!isWorkbenchFrame(event) || !payload || (payload.theme !== 'dark' && payload.theme !== 'light')) return;
    // Older renderers send only the visible palette and omit widget settings.
    Object.assign(windowState, windowAppearance(payload, windowState));
    saveWindowState();
    if (mainWindow) applyWindowTheme(mainWindow, { ...windowState, bg: payload.bg, fg: payload.fg });
  });

  ipcMain.on('axis:frame:ready', (event, colors?: FrameColors) => {
    if (!isWorkbenchFrame(event)) return;
    if (mainWindow && colors) applyWindowTheme(mainWindow, { ...windowState, bg: colors.bg, fg: colors.fg });
    revealMainWindow();
  });

  ipcMain.handle('axis:dialog:pick-directory', async () => {
    const result = await dialog.showOpenDialog(mainWindow ?? undefined!, {
      properties: ['openDirectory'],
      title: '选择工作区目录',
    });
    return result.canceled || result.filePaths.length === 0 ? null : result.filePaths[0];
  });

  ipcMain.handle('axis:shell:open-external', async (_event, url: string) => {
    if (typeof url === 'string' && (url.startsWith('https://') || url.startsWith('http://'))) {
      await shell.openExternal(url);
    }
  });

  const findOfmStandaloneExecutable = (): string | null => {
    if (process.platform !== 'win32') return null;
    const roots = [
      process.env.LOCALAPPDATA ? join(process.env.LOCALAPPDATA, 'Our Free Model') : '',
      process.env.LOCALAPPDATA ? join(process.env.LOCALAPPDATA, 'Programs', 'Our Free Model') : '',
      process.env.ProgramFiles ? join(process.env.ProgramFiles, 'Our Free Model') : '',
    ].filter(Boolean);
    const names = ['Our Free Model.exe', 'our-free-model.exe'];
    for (const dir of roots) {
      for (const exe of names) {
        const candidate = join(dir, exe);
        try {
          if (existsSync(candidate) && statSync(candidate).isFile()) return candidate;
        } catch {
          // 忽略不可访问路径
        }
      }
    }
    return null;
  };

  ipcMain.handle('axis:ofm:detect', async (event) => {
    if (!isWorkbenchFrame(event)) return { installed: false, executablePath: null };
    const executablePath = findOfmStandaloneExecutable();
    return { installed: executablePath !== null, executablePath };
  });

  ipcMain.handle('axis:ofm:launch', async (event) => {
    if (!isWorkbenchFrame(event)) return { launched: false, error: 'Unauthorized frame.' };
    const executablePath = findOfmStandaloneExecutable();
    if (!executablePath) return { launched: false, error: '未在标准安装目录检测到 OFM 独立版客户端。' };
    try {
      const child = spawn(executablePath, [], {
        cwd: dirname(executablePath),
        detached: true,
        stdio: 'ignore',
        shell: false,
      });
      child.unref();
      return { launched: true, executablePath };
    } catch (error) {
      return { launched: false, error: error instanceof Error ? error.message : String(error) };
    }
  });
}

const gotLock = app.requestSingleInstanceLock();
if (!gotLock && !process.env.AXIS_ALLOW_MULTI_INSTANCE) {
  app.quit();
} else {
  app.on('second-instance', () => {
    if (mainWindow) {
      if (mainWindow.isMinimized()) mainWindow.restore();
      mainWindow.show();
      mainWindow.focus();
    }
  });

  app.whenReady().then(() => {
    registerIpc();
    void bootstrap().catch((error) => {
      console.error('Axis-Evo desktop bootstrap failed:', error);
      isQuitting = true;
      app.quit();
    });
  });

  app.on('window-all-closed', () => {
    if (process.platform !== 'darwin' || isQuitting) {
      app.quit();
    }
  });

  app.on('before-quit', event => {
    isQuitting = true;
    saveWindowState();
    globalShortcut.unregister(shortcut);
    tray?.destroy();
    tray = null;
    stopPythonRuntime(event);
  });
}
