import type { AppearancePreference, PrismPalette, ResolvedTheme } from './appearance';

export interface FrameColors {
  bg?: string;
  fg?: string;
}

export interface ThemeSyncPayload extends AppearancePreference, FrameColors {
  theme: ResolvedTheme;
  prismPalette: PrismPalette;
}

export type WindowMode = 'workbench' | 'sidebar';

export interface OfmStandaloneInfo {
  installed: boolean;
  executablePath: string | null;
}

export interface OfmLaunchResult {
  launched: boolean;
  executablePath?: string;
  error?: string;
}

export interface AxisDesktopBridge {
  readonly isElectron: true;
  readonly frameless: true;
  readonly platform: string;
  readonly version: string;
  readonly initialAppearance?: AppearancePreference;
  getWindowMode(): Promise<WindowMode>;
  setWindowMode(mode: WindowMode): Promise<void>;
  getAlwaysOnTop(): Promise<boolean>;
  setAlwaysOnTop(pinned: boolean): Promise<void>;
  onWindowModeChange(listener: (mode: WindowMode, pinned: boolean) => void): () => void;
  notifyTheme(payload: ThemeSyncPayload): void;
  notifyFrameReady(colors?: FrameColors): void;
  pickDirectory(): Promise<string | null>;
  openExternal(url: string): Promise<void>;
  detectOfmStandalone?(): Promise<OfmStandaloneInfo>;
  launchOfmStandalone?(): Promise<OfmLaunchResult>;
  onLockThesis(listener: () => void): () => void;
}
