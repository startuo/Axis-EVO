import data from './evidence.json';

type Evidence = typeof data;
type OfflineScale = Evidence['m10Memory']['standard'];
type Scale = Omit<OfflineScale, 'arms'> & {
  arms: Record<keyof OfflineScale['arms'], Omit<OfflineScale['arms']['G0'],
    'providerCacheHitRate' | 'providerPromptTokens'> & {
      providerCacheHitRate: number | null;
      providerPromptTokens: number | null;
    }>;
};

export const evidenceData: Omit<Evidence, 'm10Memory'> & {
  m10Memory: { live: boolean; standard: Scale; medium: Scale };
} = data;
export const percent = (value: number) => `${(100 * value).toFixed(2)}%`;
