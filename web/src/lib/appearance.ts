/**
 * Axis-Evo 外观与模块化交互挂件状态管理：
 * - 界面主题包：`default`（Axis 原版暖曜/暖白 + 积云背景）与 `obsidian-prism`（黑曜棱镜四配色光学切面）
 * - 四个光学/交互挂件（桌面像素伙伴、物理浅水试管、推理切工水晶、输入舱棱镜边框）均支持在两套主题下自由组合开关
 * - 持久化至 localStorage（axis.appearance.v1）并带白名单校验，防止脏缓存引发异常
 */
import type { PrismAccent, PrismPalette, Settings, ThemeMode } from '@axis/protocol';
import {
  APPEARANCE_STORAGE_KEY, cacheAppearance, DEFAULT_APPEARANCE, resolveActivePrismPalette, sanitizeAppearance,
  type AppearancePreference, type ResolvedTheme,
} from '../protocol/appearance';
import { getAxisDesktop } from './desktopBridge';

export { DEFAULT_APPEARANCE, sanitizeAppearance, type AppearancePreference, type ResolvedTheme };

export interface AppearanceSnapshot extends AppearancePreference {
  resolvedTheme: ResolvedTheme;
  activePrismPalette: PrismPalette;
}

export { APPEARANCE_STORAGE_KEY };

const LEGACY_THEME_KEY = 'axis.theme.v1';

export interface PrismPaletteMeta {
  id: PrismPalette;
  mode: ResolvedTheme;
  label: string;
  desc: string;
  sidebar: string;
  canvas: string;
  surface: string;
  accent: string;
}

export const OBSIDIAN_PRISM_PALETTES: readonly PrismPaletteMeta[] = [
  {
    id: 'obsidian',
    mode: 'dark',
    label: '深空黑曜',
    desc: '冷调高对比代码配色',
    sidebar: '#09090B',
    canvas: '#0E0E11',
    surface: '#161922',
    accent: '#4285F4',
  },
  {
    id: 'warm',
    mode: 'dark',
    label: '暖炭玄岩',
    desc: '低蓝光夜间沉静配色',
    sidebar: '#10100F',
    canvas: '#141413',
    surface: '#1D1C1A',
    accent: '#D97757',
  },
  {
    id: 'crystal',
    mode: 'light',
    label: '白昼冷晶',
    desc: '冷调浅灰蓝明快工作区',
    sidebar: '#E8EEF6',
    canvas: '#F4F7FB',
    surface: '#FFFFFF',
    accent: '#2563EB',
  },
  {
    id: 'alabaster',
    mode: 'light',
    label: '暖白画册',
    desc: '暖白纸色柔和阅读对比',
    sidebar: '#EBE6DC',
    canvas: '#F6F4EE',
    surface: '#FFFDF8',
    accent: '#C25934',
  },
];

export interface PrismAccentMeta {
  id: PrismAccent;
  label: string;
  swatch: string;
}

export const OBSIDIAN_PRISM_ACCENTS: readonly PrismAccentMeta[] = [
  { id: 'default', label: '棱镜光谱', swatch: 'linear-gradient(135deg, #4285F4, #9B72CB, #EA4335, #FBBC04)' },
  { id: 'cobalt', label: '钴蓝', swatch: '#3186FF' },
  { id: 'iris', label: '鸢尾紫', swatch: '#8B5CF6' },
  { id: 'amber', label: '琥珀金', swatch: '#D97706' },
  { id: 'mono', label: '纯银钛', swatch: '#94A3B8' },
];

function getSystemTheme(): ResolvedTheme {
  if (typeof window === 'undefined' || typeof window.matchMedia !== 'function') return 'dark';
  return window.matchMedia('(prefers-color-scheme: light)').matches ? 'light' : 'dark';
}

export function resolveThemeMode(mode: ThemeMode): ResolvedTheme {
  if (mode === 'system') return getSystemTheme();
  return mode;
}

export function readStoredAppearance(): AppearancePreference | null {
  try {
    const raw = localStorage.getItem(APPEARANCE_STORAGE_KEY);
    if (!raw) return null;
    const parsed: unknown = JSON.parse(raw);
    return parsed && typeof parsed === 'object' && !Array.isArray(parsed) ? sanitizeAppearance(parsed) : null;
  } catch {
    return null;
  }
}

export function applyAppearanceToDocument(snap: AppearanceSnapshot): void {
  if (typeof document === 'undefined') return;
  const root = document.documentElement;
  root.dataset.theme = snap.resolvedTheme;
  root.dataset.uiStyle = snap.uiStyle;
  root.dataset.prismPalette = snap.activePrismPalette;
  root.dataset.prismAccent = snap.prismAccent;
  root.dataset.motionTier = snap.motionTier;
  // Persist on the edit itself, even when the view is unmounted before the next paint.
  getAxisDesktop()?.notifyTheme({ ...appearanceToSettingsPatch(snap), prismPalette: snap.activePrismPalette });
  try {
    localStorage.setItem(LEGACY_THEME_KEY, snap.resolvedTheme);
  } catch {
    // The live document still reflects the active theme when storage is disabled.
  }
}

function buildSnapshot(pref: AppearancePreference): AppearanceSnapshot {
  const resolvedTheme = resolveThemeMode(pref.themeMode);
  return {
    ...pref,
    resolvedTheme,
    activePrismPalette: resolveActivePrismPalette(pref, resolvedTheme),
  };
}

export function loadAppearancePreference(): AppearancePreference | null {
  // Port reuse may expose an older origin cache. The desktop snapshot spans ports.
  const initial = getAxisDesktop()?.initialAppearance;
  if (initial) return initial;
  const stored = readStoredAppearance();
  if (stored) return stored;
  try {
    const legacy = localStorage.getItem(LEGACY_THEME_KEY);
    if (legacy !== 'light' && legacy !== 'dark') return null;
    const migrated = { ...DEFAULT_APPEARANCE, themeMode: legacy } as const;
    cacheAppearance(window, migrated);
    return migrated;
  } catch {
    return null;
  }
}

const initialPreference = loadAppearancePreference();
let locallySet = initialPreference !== null;
let currentPref: AppearancePreference = initialPreference ?? DEFAULT_APPEARANCE;
let currentSnapshot: AppearanceSnapshot = buildSnapshot(currentPref);
const listeners = new Set<() => void>();
let mediaBound = false;

function emit(): void {
  currentSnapshot = buildSnapshot(currentPref);
  applyAppearanceToDocument(currentSnapshot);
  for (const fn of listeners) fn();
}

function ensureSystemMediaListener(): void {
  if (mediaBound || typeof window === 'undefined' || typeof window.matchMedia !== 'function') return;
  mediaBound = true;
  const mq = window.matchMedia('(prefers-color-scheme: light)');
  const onChange = () => {
    if (currentPref.themeMode === 'system') emit();
  };
  if (typeof mq.addEventListener === 'function') mq.addEventListener('change', onChange);
}

export function getAppearanceSnapshot(): AppearanceSnapshot {
  return currentSnapshot;
}

export function subscribeAppearance(listener: () => void): () => void {
  ensureSystemMediaListener();
  listeners.add(listener);
  return () => {
    listeners.delete(listener);
  };
}

export function setAppearancePreference(patch: Partial<AppearancePreference>): AppearanceSnapshot {
  locallySet = true;
  currentPref = sanitizeAppearance({ ...currentPref, ...patch });
  cacheAppearance(window, currentPref);
  emit();
  return currentSnapshot;
}

export function selectPrismPalette(palette: PrismPalette): AppearanceSnapshot {
  if (palette === 'obsidian' || palette === 'warm') {
    return setAppearancePreference({
      uiStyle: 'obsidian-prism',
      themeMode: 'dark',
      prismDarkPalette: palette,
    });
  }
  return setAppearancePreference({
    uiStyle: 'obsidian-prism',
    themeMode: 'light',
    prismLightPalette: palette,
  });
}

export function toggleResolvedTheme(): AppearanceSnapshot {
  const next: ResolvedTheme = currentSnapshot.resolvedTheme === 'dark' ? 'light' : 'dark';
  return setAppearancePreference({ themeMode: next });
}

export function resetAppearancePreference(): AppearanceSnapshot {
  return setAppearancePreference(DEFAULT_APPEARANCE);
}

/** 启动设置仅在本地没有外观选择时用于初始化。 */
export function hydrateAppearanceFromSettings(settings: Settings | null): AppearanceSnapshot {
  if (!settings || locallySet) return currentSnapshot;
  currentPref = sanitizeAppearance(settings);
  emit();
  return currentSnapshot;
}

export function appearanceToSettingsPatch(snap: AppearanceSnapshot) {
  const { resolvedTheme, activePrismPalette: _, ...preference } = snap;
  return { ...preference, theme: resolvedTheme };
}

export function applyAppearanceSettings(patch: Partial<AppearancePreference> & { theme?: ResolvedTheme }) {
  const { theme, ...changes } = patch;
  if (theme && !changes.themeMode) changes.themeMode = theme;
  // The UI sends its own latest snapshot through settings.set after a local edit.
  if ((Object.keys(changes) as (keyof AppearancePreference)[]).some(key => changes[key] !== currentPref[key])) {
    setAppearancePreference(changes);
  }
}
