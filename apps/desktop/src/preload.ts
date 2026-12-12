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
  notifyTheme(payload) {
    ipcRenderer.send('axis:theme:sync', payload);
  },
  notifyFrameReady(colors) {
    ipcRenderer.send('axis:frame:ready', colors);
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

// Older Web builds read only the origin cache in their first script.
if (bridge.initialAppearance) cacheAppearance(window, bridge.initialAppearance);
contextBridge.exposeInMainWorld('axisDesktop', bridge);
