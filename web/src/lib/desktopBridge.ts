/**
 * Electron 无边框桌面宿主桥接类型与安全读取辅助。
 * 在普通浏览器 / Vitest 环境下返回 undefined，不影响原有 WebView2 或浏览器运行模式。
 */
import type { AxisDesktopBridge } from '../protocol/desktop';

export function getAxisDesktop(): AxisDesktopBridge | undefined {
  if (typeof window === 'undefined') return undefined;
  const candidate = (window as Window & { axisDesktop?: AxisDesktopBridge }).axisDesktop;
  return candidate?.isElectron ? candidate : undefined;
}
