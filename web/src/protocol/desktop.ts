import type { AppearancePreference, PrismPalette, ResolvedTheme } from './appearance';

export interface FrameColors {
  bg?: string;
  fg?: string;
}

export interface ThemeSyncPayload extends AppearancePreference, FrameColors {
  theme: ResolvedTheme;
  prismPalette: PrismPalette;
}

export interface AxisDesktopBridge {
  readonly isElectron: true;
  readonly frameless: true;
  readonly platform: string;
  readonly version: string;
  readonly initialAppearance?: AppearancePreference;
  notifyTheme(payload: ThemeSyncPayload): void;
  notifyFrameReady(colors?: FrameColors): void;
  pickDirectory(): Promise<string | null>;
  openExternal(url: string): Promise<void>;
  onLockThesis(listener: () => void): () => void;
}
