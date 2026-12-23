import { contextBridge, ipcRenderer } from 'electron';

import type { AxisDesktopBridge } from '../../../web/src/protocol/desktop';
import { cacheAppearance } from '../../../web/src/protocol/appearance';

declare const __AXIS_VERSION__: string;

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
  version: __AXIS_VERSION__,
  initialAppearance: ipcRenderer.sendSync('axis:theme:initial'),
  getWindowMode: () => ipcRenderer.invoke('axis:mode:get'),
  setWindowMode: mode => ipcRenderer.invoke('axis:mode:set', mode),
  getAlwaysOnTop: () => ipcRenderer.invoke('axis:pin:get'),
  setAlwaysOnTop: pinned => ipcRenderer.invoke('axis:pin:set', pinned),
  onWindowModeChange(listener) {
    const handler = (_: Electron.IpcRendererEvent, ...args: Parameters<typeof listener>) => listener(...args);
    ipcRenderer.on('axis:mode:change', handler);
    return () => { ipcRenderer.removeListener('axis:mode:change', handler); };
  },
  notifyTheme(payload) {
    ipcRenderer.send('axis:theme:sync', payload);
  },
  notifyFrameReady(colors) {
    ipcRenderer.send('axis:frame:ready', colors);
  },
  pickDirectory: () => ipcRenderer.invoke('axis:dialog:pick-directory'),
  openExternal: (url: string) => ipcRenderer.invoke('axis:shell:open-external', url),
  detectOfmStandalone: () => ipcRenderer.invoke('axis:ofm:detect'),
  launchOfmStandalone: () => ipcRenderer.invoke('axis:ofm:launch'),
  onLockThesis(listener: () => void) {
    const handler = () => listener();
    ipcRenderer.on('axis:lock-thesis', handler);
    return () => {
      ipcRenderer.removeListener('axis:lock-thesis', handler);
    };
  },
};

// Older Web builds read only the origin cache in their first script.
if (bridge.initialAppearance) cacheAppearance(window, bridge.initialAppearance);
contextBridge.exposeInMainWorld('axisDesktop', bridge);
