export interface ConstellationStats {
  skills: number;
  activeSkills: number;
  totalTokensSaved: number;
  misleadingRejected: number;
  memories: number;
  l0Count: number;
  pitfallSignals: number;
  pendingCycles: number;
  pendingMemories: number;
  tombstoneCount: number;
}

export type SkillHealth = 'LEAN' | 'BLOATED' | 'CONFLICT_RISK' | 'RETIRE_CANDIDATE';
export const SKILL_HEALTH_LABEL: Record<SkillHealth, string> = {
  LEAN: '精炼', BLOATED: '臃肿', CONFLICT_RISK: '触发冲突', RETIRE_CANDIDATE: '待退场评估',
};
export type SkillHealthAudit = {
  healthStatus: SkillHealth; tokenCount: number; scaffoldingRatio: number; hardRuleCount: number;
  hardRuleDensity: number; conflict: boolean;
};
export type OverlapPair = { source: string; target: string; similarity: number; keywords: string[] };

type Base = { id: string; label: string };
export type EvolutionCycle = Base & {
  kind: 'evolution_cycle'; skillId: string; status: string;
  action: 'REFINE' | 'PRUNE' | 'REJECT' | 'RETIRE' | null;
  pending: boolean; retireRecommended: boolean; canPrune: boolean;
  candidateVersion: number | null;
  tokens: { beforeTokens: number; afterTokens: number } | null;
  outcome: { status: string; total: number; referencePassed: number; candidatePassed: number;
    reasons: string[];
    noSkillPassed: number | null; noSkillTotal: number | null;
    positionStatus: string | null; forward: string | null; reverse: string | null };
};

export type ConstellationNode =
  | (Base & { kind: 'skill'; skillId: string; version: number; tokenDelta: number; archived: boolean; retireRecommended: boolean; audit?: SkillHealthAudit | null; auditSources?: { turnId: string; label: string }[] })
  | (Base & { kind: 'skill_discovery'; sourceId: string; path: string; audit?: SkillHealthAudit })
  | (Base & { kind: 'skill_version'; skillId: string; version: number; preferred: boolean; tokens: number; diff: string; cycleId: string | null })
  | EvolutionCycle
  | (Base & { kind: 'memory'; status: string; summary: string; content: string; category: string; l0: boolean })
  | (Base & { kind: 'evidence'; status: string; detail: string; turnId: string; conversationId: string;
    skillId: string | null; triageReady: boolean });

export interface ConstellationEdge {
  source: string;
  target: string;
  kind: 'PITFALL_TRIGGERS_SKILL' | 'SKILL_EVOLVED_TO' | 'EVIDENCE_BACKS_MEMORY' | 'MEMORY_SUPERSEDES' | 'SKILL_TRIGGER_OVERLAP';
  action: EvolutionCycle['action'];
  similarity?: number;
  keywords?: string[];
}

export interface Constellation {
  workspaceId: string;
  generatedAt: string;
  stats: ConstellationStats;
  discoveryTruncated?: boolean;
  activeInConversation: Array<{ skillId: string; label: string; version: number }>;
  nodes: ConstellationNode[];
  edges: ConstellationEdge[];
}
