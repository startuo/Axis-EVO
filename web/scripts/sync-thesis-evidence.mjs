import { readFile, writeFile } from 'node:fs/promises';

const source = process.argv[2];
if (!source) throw new Error('Usage: node web/scripts/sync-thesis-evidence.mjs <metrics_bundle.json>');
const raw = JSON.parse(await readFile(source, 'utf8'));

const number = value => {
  if (!Number.isFinite(value)) throw new TypeError('Invalid evidence number');
  return value;
};
const optional = value => value == null || value === 'NOT_RUN' ? null : number(value);
const truth = value => {
  if (typeof value !== 'boolean') throw new TypeError('Invalid evidence check');
  return value;
};
const fields = (row, keys) => Object.fromEntries(keys.map(key => [key, number(row[key])]));
const arms = (rows, ids, map) => Object.fromEntries(ids.map(id => [id, map(rows[id])]));
const invariants = ['forgottenTextAbsent', 'resurrectionBlocked', 'workspacePreFilter'];
const scale = row => ({
  live: row.mode === 'live' && row.live === 'MEASURED',
  noiseItemsPerCorpus: number(row.noiseItemsPerCorpus),
  externalRequests: number(row.externalRequests),
  offlineNetSavings: number(row.offlineBenefitVsTax.G2InputSavedAgainstFullDump),
  adversarial: Object.fromEntries(invariants.map(key => [key, truth(row.adversarial[key])])),
  arms: arms(row.arms, ['G0', 'G1', 'G2'], arm => ({
    ...fields(arm, ['passed', 'total', 'offlineInputTokens', 'offlinePrefixAverage']),
    providerPromptTokens: optional(arm.providerPromptTokens),
    providerCacheHitRate: optional(arm.providerCacheHitRate),
  })),
});
const analysis = raw.errorAnalysis;
const overRetrieval = analysis?.m10LiveOverRetrievalFinding.match(
  /achieved (\d+(?:\.\d+)?)% memory retrieval precision .*?hit the (\d+)-hop per-session tool budget/,
);
if (analysis && !overRetrieval) throw new TypeError('Invalid M10 live error analysis');
const human = raw.humanHabitLive;
const turn = predicate => {
  const entry = human.turns.find(predicate);
  if (!entry) throw new TypeError('Missing cross-session evidence turn');
  return entry;
};
const trace = [
  ['remember', turn(entry => entry.prompt.startsWith('/remember [preference]'))],
  ['recall', turn(entry => entry.session.startsWith('S2-') && !entry.prompt.startsWith('/'))],
  ['forget', turn(entry => entry.prompt.startsWith('/forget '))],
  ['recheck', turn(entry => entry.session.startsWith('S3-'))],
].map(([step, entry]) => ({
  step,
  completed: entry.metrics.terminalStatus === 'COMPLETED',
  requests: number(entry.metrics.modelRequests),
  cacheHitRate: optional(entry.metrics.cacheHitRate),
  invalidatedSnapshots: step === 'forget' ? JSON.parse(entry.reply).invalidatedSnapshotIds.length : null,
}));
const output = {
  generatedAt: new Date(raw.generatedAt).toISOString(),
  m86Live: { ephemeralHitRates: raw.m86Live.ephemeralHitRates.map(number), autoHitRates: raw.m86Live.autoHitRates.map(number) },
  m95Live: {
    ...fields(raw.m95Live, ['providerRequests', 'misleadingRejected']),
    sameModelJudge: raw.m95Live.judgeBasis === 'SAME_MODEL_FRESH_CONTEXT_NOT_CROSS_MODEL',
    results: arms(raw.m95Live.results, ['G0', 'G1', 'G2', 'G3'], arm =>
      fields(arm, ['passed', 'total', 'heldOutPassed', 'heldOutTotal', 'priorPasses', 'retainedPasses', 'tokens'])),
    positionSwap: fields(raw.m95Live.positionSwap, ['comparable', 'flips']),
  },
  m10Memory: {
    live: truth(raw.m10Memory.live),
    standard: scale(raw.m10Memory.standard),
    medium: scale(raw.m10Memory.medium),
  },
  errorAnalysis: analysis ? {
    retrievalPrecisionPct: Number(overRetrieval[1]),
    perSessionToolHopLimit: Number(overRetrieval[2]),
    ...fields(analysis.m10LiveScaleInflection, ['mediumPromptTokensSaved', 'mediumUncachedEffectiveReductionPct']),
  } : null,
  humanHabitLive: {
    live: human.mode === 'live' && human.modelId === 'qwen4-max',
    trace,
    checks: {
      crossSessionRecallPassed: truth(human.checks.crossSessionRecallPassed),
      postForgetL0SnapshotClean: truth(human.checks.postForgetL0SnapshotClean),
      postForgetSessionRuleRetained: truth(human.checks.postForgetSessionRuleRetained),
      inSessionPostForgetAckClean: truth(human.checks.inSessionPostForgetAckClean),
      sameSessionCacheHitRateT4: number(human.checks.sameSessionCacheHitRateT4),
    },
  },
};
await writeFile(new URL('../src/views/thesis/evidence.json', import.meta.url), JSON.stringify(output, null, 2) + '\n');
