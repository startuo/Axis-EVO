/** Shared by the renderer and the Windows host. Keep this free of browser and Electron imports. */
export const choices = {
  uiStyle: ['default', 'obsidian-prism'],
  themeMode: ['dark', 'light', 'system'],
  prismDarkPalette: ['obsidian', 'warm'],
  prismLightPalette: ['crystal', 'alabaster'],
  prismAccent: ['default', 'cobalt', 'iris', 'amber', 'mono'],
  motionTier: ['standard', 'focus'],
} as const;

export type AppearancePreference = {
  [K in keyof typeof choices]: typeof choices[K][number];
} & {
  prismMascots: boolean;
  prismVial: boolean;
  prismCrystal: boolean;
  prismRim: boolean;
};
export type ResolvedTheme = Exclude<AppearancePreference['themeMode'], 'system'>;
export type PrismPalette = AppearancePreference['prismDarkPalette' | 'prismLightPalette'];

export const APPEARANCE_STORAGE_KEY = 'axis.appearance.v1';

/** A per-origin projection. Reading localStorage itself can throw when disabled. */
export function cacheAppearance(target: Pick<Window, 'localStorage'>, preference: AppearancePreference): void {
  try {
    target.localStorage.setItem(APPEARANCE_STORAGE_KEY, JSON.stringify(preference));
  } catch {
    // The live preference and the desktop snapshot remain available without this cache.
  }
}

export const DEFAULT_APPEARANCE: AppearancePreference = {
  uiStyle: 'default',
  themeMode: 'dark',
  prismDarkPalette: 'obsidian',
  prismLightPalette: 'crystal',
  prismAccent: 'default',
  prismMascots: true,
  prismVial: false,
  prismCrystal: false,
  prismRim: false,
  motionTier: 'standard',
};

export function resolveActivePrismPalette(
  pref: Pick<AppearancePreference, 'prismDarkPalette' | 'prismLightPalette'>,
  resolvedTheme: ResolvedTheme,
): PrismPalette {
  return resolvedTheme === 'light' ? pref.prismLightPalette : pref.prismDarkPalette;
}

/** Older records stored just the visible palette and inferred the three optical switches. */
export function sanitizeAppearance(raw: unknown, previous?: AppearancePreference): AppearancePreference {
  const record = raw && typeof raw === 'object' ? raw as Record<string, unknown> : {};
  function read<K extends keyof typeof choices>(key: K, legacy?: unknown): AppearancePreference[K] {
    const options: readonly unknown[] = choices[key];
    if (options.includes(record[key])) return record[key] as AppearancePreference[K];
    if (options.includes(legacy)) return legacy as AppearancePreference[K];
    return (previous ?? DEFAULT_APPEARANCE)[key];
  }
  const uiStyle = read('uiStyle');
  const optical = uiStyle === 'obsidian-prism';
  return {
    uiStyle,
    themeMode: read('themeMode', record.theme),
    prismDarkPalette: read('prismDarkPalette', record.prismPalette),
    prismLightPalette: read('prismLightPalette', record.prismPalette),
    prismAccent: read('prismAccent'),
    motionTier: read('motionTier'),
    prismMascots: typeof record.prismMascots === 'boolean' ? record.prismMascots : (previous ?? DEFAULT_APPEARANCE).prismMascots,
    prismVial: typeof record.prismVial === 'boolean' ? record.prismVial : previous?.prismVial ?? optical,
    prismCrystal: typeof record.prismCrystal === 'boolean' ? record.prismCrystal : previous?.prismCrystal ?? optical,
    prismRim: typeof record.prismRim === 'boolean' ? record.prismRim : previous?.prismRim ?? optical,
  };
}
