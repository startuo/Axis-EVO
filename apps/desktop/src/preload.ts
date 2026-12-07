import { contextBridge, ipcRenderer } from 'electron';

declare const __AXIS_VERSION__: string | undefined;

export interface ThemeSyncPayload {
  theme: 'dark' | 'light';
  themeMode: string;
  uiStyle: string;
  prismPalette?: string;
  prismAccent?: string;
  motionTier?: string;
  bg?: string;
  fg?: string;
}

export interface AxisDesktopBridge {
  readonly isElectron: true;
  readonly frameless: true;
  readonly platform: NodeJS.Platform;
  readonly version: string;
  notifyTheme(payload: ThemeSyncPayload): void;
  notifyFrameReady(): void;
  pickDirectory(): Promise<string | null>;
  openExternal(url: string): Promise<void>;
  onLockThesis(listener: () => void): () => void;
}

function readArg(prefix: string): string {
  const hit = process.argv.find((arg) => arg.startsWith(prefix));
  return hit ? hit.slice(prefix.length) : '';
}

function hydrateInitialAppearance(): void {
  const encoded = readArg('--axis-initial-appearance=');
  if (!encoded) return;
  try {
    const decoded = Buffer.from(encoded, 'base64').toString('utf-8');
    if (!window.localStorage.getItem('axis.appearance.v1')) {
      window.localStorage.setItem('axis.appearance.v1', decoded);
    }
  } catch {
    // 非 http 源或 storage 不可用时静默跳过
  }
}

hydrateInitialAppearance();

function markDesktopFrame(): void {
  const root = document.documentElement;
  if (!root) return;
  root.dataset.desktopFrame = 'electron';
  root.dataset.desktopPlatform = process.platform;
}

markDesktopFrame();
if (document.readyState === 'loading') {
  document.addEventListener('DOMContentLoaded', markDesktopFrame, { once: true });
}

const bridge: AxisDesktopBridge = {
  isElectron: true,
  frameless: true,
  platform: process.platform,
  version: readArg('--axis-version=') || (typeof __AXIS_VERSION__ === 'string' ? __AXIS_VERSION__ : '0.2.0-preview.1'),
  notifyTheme(payload: ThemeSyncPayload) {
    ipcRenderer.send('axis:theme:sync', payload);
  },
  notifyFrameReady() {
    ipcRenderer.send('axis:frame:ready');
  },
  pickDirectory: () => ipcRenderer.invoke('axis:dialog:pick-directory'),
  openExternal: (url: string) => ipcRenderer.invoke('axis:shell:open-external', url),
  onLockThesis(listener: () => void) {
    const handler = () => listener();
    ipcRenderer.on('axis:lock-thesis', handler);
    return () => {
      ipcRenderer.removeListener('axis:lock-thesis', handler);
    };
  },
};

contextBridge.exposeInMainWorld('axisDesktop', bridge);
