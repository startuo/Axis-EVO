export const CATEGORY_NAMES = {
  constraint: '约束', pitfall: '避坑', decision: '决策', preference: '偏好', fact: '事实',
} as const;

export type Category = keyof typeof CATEGORY_NAMES;
export type Scope = 'workspace' | 'global';
export type MemoryFlag = 'allowL0Injection' | 'allowToolRetrieval' | 'allowVaultExport';

export interface MemoryItem extends Record<MemoryFlag, boolean> {
  id: string;
  scope: Scope;
  category: Category;
  status: 'confirmed' | 'candidate' | 'conflict_pending' | 'superseded';
  title: string;
  summary: string;
  content: string;
  evidenceCount: number;
  source?: string;
  hitCount: number;
  conflictWith?: Pick<MemoryItem, 'id' | 'title' | 'summary'>;
}

export interface MemorySnapshot {
  snapshotId: string;
  epoch: number;
  tokenCount: number;
  budgetTokens: number;
  itemCount: number;
  renderedText: string;
  invalidatedAt: string | null;
  invalidatedReason: string | null;
}

export interface MemoryList {
  items: MemoryItem[];
  pending: MemoryItem[];
  tombstoneCount: number;
  pitfallSignals: Array<{ memoryId: string; title: string }>;
  metrics: {
    totalItems: number;
    confirmedCount: number;
    pendingCount: number;
    averageL0Tokens: number;
    l0Rebuilds: number;
    retrievalHits: number;
  };
}
