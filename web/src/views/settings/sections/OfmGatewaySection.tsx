/**
 * OFM 本地网关专属支持页（类 DSH 插件体验，外部松耦合 HTTP 适配）：
 * - 复用用户本机已运行的 DSH OFM 转发（18899）或独立版（18900），绝不读写 ~/.dsh/ 配置或凭据
 * - 提供网关健康状态、170+ 模型车道看板、一键接入/测速/设为默认、32 槽位配额可视化与 axis-skills 演化协同
 */
import { useCallback, useEffect, useMemo, useRef, useState } from 'react';
import type { Profile, ProviderProtocol, Settings } from '@axis/protocol';
import {
  Check, Copy, ExternalLink, Eye, EyeOff, FlaskConical, KeyRound, LoaderCircle,
  Plus, Radio, RefreshCw, Search, Star, Trash2, Zap,
} from 'lucide-react';
import { useToast } from '../../../components/Toasts';
import { getAxisDesktop } from '../../../lib/desktopBridge';
import {
  formatContextK, formatOfmProfileName, inferModelVendor, isLoopbackEndpoint,
  isOfmComboModel, isOfmGatewayEndpoint, normalizeEndpoint,
} from '../../../lib/providers';
import { diagnosticFromError, diagnosticMessage, type ModelMetadata, type ProviderCatalog } from '../native';
import { EmptyHint, Field, SectionHeader, Select, TextInput } from '../ui';
import './ofmGateway.css';

type RequestFn = <T = unknown>(method: string, params?: Record<string, unknown>) => Promise<T>;
type SourceMode = 'dsh' | 'standalone' | 'custom';
type OfmTab = 'pool' | 'connected' | 'evolve';
type OfmProtocol = Extract<ProviderProtocol, 'openai-compatible' | 'anthropic-compatible'>;

interface LocalProbeResult {
  reachable: boolean;
  status: 'READY' | 'AUTH_REQUIRED' | 'OFFLINE';
  port: number;
  httpStatus?: number | null;
  latencyMs?: number | null;
}

interface DiscoverResponse {
  status?: string;
  models?: string[];
  modelIds?: string[];
  modelMetadata?: ModelMetadata[];
  excludedCount?: number;
}

interface TestResult {
  ok: boolean;
  latencyMs?: number;
  error?: string;
  diagnosticCode?: string;
}

interface OfmPrefs {
  sourceMode: SourceMode;
  customEndpoint: string;
  protocol: OfmProtocol;
  dshConsoleUrl: string;
}

const PREFS_KEY = 'axis.ofm.prefs.v1';
const DSH_ENDPOINT = 'http://127.0.0.1:18899/v1';
const STANDALONE_ENDPOINT = 'http://127.0.0.1:18900/v1';
const DEFAULT_DSH_CONSOLE = 'http://127.0.0.1:3080';
const MAX_ACTIVE_PROFILES = 32;
const INITIAL_VISIBLE_MODELS = 60;

const DEFAULT_PREFS: OfmPrefs = {
  sourceMode: 'dsh',
  customEndpoint: 'http://127.0.0.1:18899/v1',
  protocol: 'openai-compatible',
  dshConsoleUrl: DEFAULT_DSH_CONSOLE,
};

function loadPrefs(): OfmPrefs {
  try {
    const raw = localStorage.getItem(PREFS_KEY);
    if (!raw) return DEFAULT_PREFS;
    const parsed = JSON.parse(raw) as Partial<OfmPrefs>;
    const sourceMode: SourceMode = parsed.sourceMode === 'standalone' || parsed.sourceMode === 'custom'
      ? parsed.sourceMode
      : 'dsh';
    const protocol: OfmProtocol = parsed.protocol === 'anthropic-compatible'
      ? 'anthropic-compatible'
      : 'openai-compatible';
    const customEndpoint = typeof parsed.customEndpoint === 'string' && parsed.customEndpoint.trim()
      ? parsed.customEndpoint.trim()
      : DEFAULT_PREFS.customEndpoint;
    const dshConsoleUrl = typeof parsed.dshConsoleUrl === 'string' && parsed.dshConsoleUrl.trim()
      ? parsed.dshConsoleUrl.trim()
      : DEFAULT_DSH_CONSOLE;
    return { sourceMode, customEndpoint, protocol, dshConsoleUrl };
  } catch {
    return DEFAULT_PREFS;
  }
}

function savePrefs(prefs: OfmPrefs): void {
  try {
    // 仅持久化非敏感本地端点与协议选择，绝不保存 API 密钥
    localStorage.setItem(PREFS_KEY, JSON.stringify(prefs));
  } catch {
    // localStorage 不可用时静默跳过
  }
}

function errorMessage(error: unknown): string {
  return error instanceof Error ? error.message : String(error);
}

function endpointMatchesGateway(profileEndpoint: string, gatewayBase: string): boolean {
  const p = normalizeEndpoint(profileEndpoint).toLowerCase();
  const g = normalizeEndpoint(gatewayBase).toLowerCase();
  if (!p || !g) return false;
  if (p === g) return true;
  return p === `${g}/chat/completions` || p === `${g}/messages` || p === `${g}/v1/messages`;
}

function openExternalUrl(url: string): void {
  const desktop = getAxisDesktop();
  if (desktop?.openExternal) {
    void desktop.openExternal(url);
    return;
  }
  window.open(url, '_blank', 'noopener,noreferrer');
}

export function OfmGatewaySection({
  profiles,
  settings,
  request,
  catalog,
  onOpenProfiles,
}: {
  profiles: Profile[];
  settings: Settings | null;
  request: RequestFn;
  catalog?: ProviderCatalog;
  onOpenProfiles?: () => void;
}) {
  const toast = useToast();
  const [prefs, setPrefs] = useState<OfmPrefs>(loadPrefs);
  const [apiKey, setApiKey] = useState('');
  const [showKey, setShowKey] = useState(false);
  const [keyEditorOpen, setKeyEditorOpen] = useState(false);

  const [probe, setProbe] = useState<LocalProbeResult | 'loading' | null>(null);
  const [models, setModels] = useState<string[]>([]);
  const [metadataMap, setMetadataMap] = useState<Record<string, ModelMetadata>>({});
  const [excludedCount, setExcludedCount] = useState(0);
  const [fetchState, setFetchState] = useState<'idle' | 'loading' | 'done' | 'error'>('idle');
  const [fetchError, setFetchError] = useState('');

  const [activeTab, setActiveTab] = useState<OfmTab>('pool');
  const [laneFilter, setLaneFilter] = useState<string>('ALL');
  const [searchQuery, setSearchQuery] = useState('');
  const [showAllModels, setShowAllModels] = useState(false);

  const [busyModels, setBusyModels] = useState<Record<string, boolean>>({});
  const [tests, setTests] = useState<Record<string, TestResult | 'pending'>>({});
  const [batchTesting, setBatchTesting] = useState(false);
  const [activatingId, setActivatingId] = useState<string | null>(null);
  const [addedProfiles, setAddedProfiles] = useState<Profile[]>([]);
  const [removedIds, setRemovedIds] = useState<Set<string>>(new Set());
  const [activeOverrideId, setActiveOverrideId] = useState<string | undefined>(undefined);

  // Skill 演化协同表单状态
  const [evolveModel, setEvolveModel] = useState('');
  const [evolveProposal, setEvolveProposal] = useState('<proposalId>');
  const [evolveSuite, setEvolveSuite] = useState('suite.json');
  const [evolveCandidates, setEvolveCandidates] = useState('3');
  const [copiedCmd, setCopiedCmd] = useState(false);

  const epochRef = useRef(0);

  const activeEndpoint = prefs.sourceMode === 'dsh'
    ? DSH_ENDPOINT
    : prefs.sourceMode === 'standalone'
      ? STANDALONE_ENDPOINT
      : prefs.customEndpoint.trim();

  const updatePrefs = (patch: Partial<OfmPrefs>) => {
    setPrefs((prev) => {
      const next = { ...prev, ...patch };
      savePrefs(next);
      return next;
    });
  };

  const visibleProfiles = useMemo(() => {
    const byId = new Map<string, Profile>();
    for (const p of profiles) {
      if (!removedIds.has(p.id)) byId.set(p.id, p);
    }
    for (const p of addedProfiles) {
      if (!removedIds.has(p.id) && !byId.has(p.id)) byId.set(p.id, p);
    }
    return [...byId.values()];
  }, [profiles, addedProfiles, removedIds]);

  // 归属当前 OFM 网关端点的已接入连接（按 modelId 建索引）
  const ofmProfiles = useMemo(
    () => visibleProfiles.filter((p) => endpointMatchesGateway(p.endpoint, activeEndpoint) || isOfmGatewayEndpoint(p.endpoint)),
    [visibleProfiles, activeEndpoint],
  );

  const currentEndpointProfiles = useMemo(
    () => visibleProfiles.filter((p) => endpointMatchesGateway(p.endpoint, activeEndpoint)),
    [visibleProfiles, activeEndpoint],
  );

  const connectedByModel = useMemo(() => {
    const map = new Map<string, Profile>();
    for (const p of currentEndpointProfiles) {
      map.set(p.modelId, p);
    }
    return map;
  }, [currentEndpointProfiles]);

  // 自动识别已有 OFM 连接保存过的凭据引用，避免每次切页重新粘贴密钥
  const savedOfmCredentialRef = useMemo(() => {
    const fromCurrent = currentEndpointProfiles.find(
      (p) => p.credentialConfigured && (p.credentialRef ?? p.credentialEnv) && (p.credentialRef ?? p.credentialEnv) !== 'local_no_auth',
    );
    if (fromCurrent) return fromCurrent.credentialRef ?? fromCurrent.credentialEnv;
    const fromAnyOfm = ofmProfiles.find(
      (p) => p.credentialConfigured && (p.credentialRef ?? p.credentialEnv) && (p.credentialRef ?? p.credentialEnv) !== 'local_no_auth',
    );
    if (fromAnyOfm) return fromAnyOfm.credentialRef ?? fromAnyOfm.credentialEnv;
    return undefined;
  }, [currentEndpointProfiles, ofmProfiles]);

  const savedRefConfigured = useMemo(() => {
    if (!savedOfmCredentialRef) return false;
    const refEntry = catalog?.credentialRefs.find((r) => r.id === savedOfmCredentialRef);
    return refEntry ? refEntry.configured : true;
  }, [savedOfmCredentialRef, catalog?.credentialRefs]);

  const activeProfileId = activeOverrideId ?? settings?.defaultProfileId;
  const totalSlotsUsed = visibleProfiles.length;
  const remainingSlots = Math.max(0, MAX_ACTIVE_PROFILES - totalSlotsUsed);
  const quotaRatio = Math.min(100, Math.round((totalSlotsUsed / MAX_ACTIVE_PROFILES) * 100));

  const fetchDirectory = useCallback(async (endpoint: string, epoch: number, keyOverride?: string, refOverride?: string) => {
    if (!endpoint || !isLoopbackEndpoint(endpoint)) return;
    setFetchState('loading');
    setFetchError('');
    try {
      const trimmedKey = (keyOverride ?? apiKey).trim();
      const chosenRef = trimmedKey ? undefined : (refOverride ?? (savedRefConfigured ? savedOfmCredentialRef : undefined));
      const res = await request<DiscoverResponse>('provider.listModels', {
        endpoint,
        protocol: prefs.protocol,
        proxy: null,
        ...(trimmedKey ? { apiKey: trimmedKey } : {}),
        ...(chosenRef ? { credentialRef: chosenRef } : {}),
      });
      if (epoch !== epochRef.current) return;
      const list = [...new Set(res.models ?? res.modelIds ?? [])];
      const meta: Record<string, ModelMetadata> = {};
      for (const item of res.modelMetadata ?? []) {
        if (item?.id) meta[item.id] = item;
      }
      setModels(list);
      setMetadataMap(meta);
      setExcludedCount(res.excludedCount ?? 0);
      setFetchState('done');
      setShowAllModels(false);
    } catch (error) {
      if (epoch !== epochRef.current) return;
      setFetchState('error');
      setFetchError(diagnosticFromError(error) ?? errorMessage(error));
    }
  }, [apiKey, prefs.protocol, request, savedOfmCredentialRef, savedRefConfigured]);

  const probeAndRefresh = useCallback(async (autoFetch = true) => {
    const target = activeEndpoint;
    const epoch = ++epochRef.current;
    if (!target || !isLoopbackEndpoint(target)) {
      setProbe(null);
      setFetchState('error');
      setFetchError('仅支持本机回环 HTTP 网关地址（例如 http://127.0.0.1:18899/v1）。');
      return;
    }
    setProbe('loading');
    setFetchError('');
    try {
      const result = await request<LocalProbeResult>('provider.probeLocal', { endpoint: target });
      if (epoch !== epochRef.current) return;
      setProbe(result);
      if (autoFetch && result.reachable) {
        // READY 时自动拉取目录；AUTH_REQUIRED 时若有输入密钥或已存凭据也尝试拉取
        if (result.status === 'READY' || apiKey.trim() || savedRefConfigured) {
          await fetchDirectory(target, epoch);
        } else {
          setKeyEditorOpen(true);
        }
      } else if (!result.reachable) {
        setModels([]);
        setMetadataMap({});
        setFetchState('idle');
      }
    } catch (error) {
      if (epoch !== epochRef.current) return;
      setProbe(null);
      setFetchState('error');
      setFetchError(diagnosticFromError(error) ?? errorMessage(error));
    }
  }, [activeEndpoint, apiKey, fetchDirectory, request, savedRefConfigured]);

  useEffect(() => {
    void probeAndRefresh(true);
    // 切换端点模式或协议时自动重新探测
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [prefs.sourceMode, prefs.protocol]);

  const annotated = useMemo(
    () => models.map((id) => ({ id, vendor: inferModelVendor(id) ?? '其他', combo: isOfmComboModel(id) })),
    [models],
  );

  const comboCount = useMemo(() => annotated.filter((m) => m.combo).length, [annotated]);

  const laneChips = useMemo(() => {
    const counts = new Map<string, number>();
    for (const item of annotated) {
      counts.set(item.vendor, (counts.get(item.vendor) ?? 0) + 1);
    }
    return [...counts.entries()]
      .sort((a, b) => {
        if (a[0] === '路由链') return -1;
        if (b[0] === '路由链') return 1;
        return b[1] - a[1] || a[0].localeCompare(b[0]);
      })
      .slice(0, 12);
  }, [annotated]);

  const activeLane = laneFilter !== 'ALL' && laneChips.some(([v]) => v === laneFilter) ? laneFilter : 'ALL';

  const filteredPool = useMemo(() => {
    const q = searchQuery.trim().toLowerCase();
    return annotated.filter((item) => {
      if (activeLane !== 'ALL' && item.vendor !== activeLane) return false;
      if (!q) return true;
      return item.id.toLowerCase().includes(q) || item.vendor.toLowerCase().includes(q);
    });
  }, [annotated, activeLane, searchQuery]);

  const visiblePool = showAllModels ? filteredPool : filteredPool.slice(0, INITIAL_VISIBLE_MODELS);

  // 非 combo 单一模型候选（用于 Skill 演化归因安全）
  const singleModelsForEvolve = useMemo(() => {
    const set = new Set<string>();
    for (const p of currentEndpointProfiles) {
      if (!isOfmComboModel(p.modelId)) set.add(p.modelId);
    }
    for (const id of models) {
      if (!isOfmComboModel(id)) set.add(id);
    }
    return [...set];
  }, [currentEndpointProfiles, models]);

  useEffect(() => {
    if (!evolveModel && singleModelsForEvolve.length > 0) {
      setEvolveModel(singleModelsForEvolve[0]);
    } else if (evolveModel && singleModelsForEvolve.length > 0 && !singleModelsForEvolve.includes(evolveModel)) {
      setEvolveModel(singleModelsForEvolve[0]);
    }
  }, [evolveModel, singleModelsForEvolve]);

  const connectModel = async (modelId: string) => {
    if (remainingSlots <= 0) {
      toast.push('error', `已达到 ${MAX_ACTIVE_PROFILES} 个活跃模型连接上限，请先移除不常用连接。`);
      return;
    }
    setBusyModels((prev) => ({ ...prev, [modelId]: true }));
    try {
      const meta = metadataMap[modelId];
      const trimmedKey = apiKey.trim();
      const reuseRef = !trimmedKey && savedRefConfigured ? savedOfmCredentialRef : undefined;
      const created = await request<Profile>('profile.save', {
        name: formatOfmProfileName(modelId),
        endpoint: activeEndpoint,
        protocol: prefs.protocol,
        modelId,
        proxy: null,
        timeoutSeconds: 120,
        ...(trimmedKey ? { apiKey: trimmedKey } : {}),
        ...(reuseRef ? { credentialRef: reuseRef } : {}),
        ...(meta?.contextWindow ? { contextWindow: meta.contextWindow } : {}),
        ...(meta?.maxOutputTokens ? { maxOutputTokens: meta.maxOutputTokens } : {}),
      });
      if (created?.id) {
        setAddedProfiles((prev) => [...prev.filter((p) => p.id !== created.id), created]);
      }
      toast.push('success', `已接入 ${modelId}`);
    } catch (error) {
      toast.push('error', `接入失败：${diagnosticFromError(error) ?? errorMessage(error)}`);
    } finally {
      setBusyModels((prev) => ({ ...prev, [modelId]: false }));
    }
  };

  const removeProfile = async (profile: Profile) => {
    setBusyModels((prev) => ({ ...prev, [profile.modelId]: true }));
    try {
      await request('profile.delete', { profileId: profile.id });
      setRemovedIds((prev) => new Set([...prev, profile.id]));
      toast.push('success', `已移除 ${profile.modelId}`);
    } catch (error) {
      toast.push('error', `移除失败：${errorMessage(error)}`);
    } finally {
      setBusyModels((prev) => ({ ...prev, [profile.modelId]: false }));
    }
  };

  const testProfile = async (profile: Profile, silent = false): Promise<boolean> => {
    setTests((prev) => ({ ...prev, [profile.id]: 'pending' }));
    try {
      const result = await request<TestResult>('profile.test', {
        profileId: profile.id,
        ...(profile.revision !== undefined ? { revision: profile.revision } : {}),
      });
      const errText = diagnosticMessage(result.diagnosticCode) ?? result.error ?? '端点未返回有效响应';
      setTests((prev) => ({ ...prev, [profile.id]: result.ok ? result : { ...result, error: errText } }));
      if (!silent) {
        if (result.ok) {
          toast.push('success', `${profile.modelId} 连通正常${result.latencyMs ? `（${result.latencyMs}ms）` : ''}`);
        } else {
          toast.push('error', `${profile.modelId} 测试失败：${errText}`);
        }
      }
      return result.ok;
    } catch (error) {
      const errText = diagnosticFromError(error) ?? errorMessage(error);
      setTests((prev) => ({ ...prev, [profile.id]: { ok: false, error: errText } }));
      if (!silent) toast.push('error', `${profile.modelId} 测试失败：${errText}`);
      return false;
    }
  };

  const batchTestConnected = async () => {
    if (batchTesting || ofmProfiles.length === 0) return;
    setBatchTesting(true);
    let okCount = 0;
    try {
      for (const profile of ofmProfiles) {
        if (await testProfile(profile, true)) okCount += 1;
      }
      const failCount = ofmProfiles.length - okCount;
      if (failCount === 0) {
        toast.push('success', `批量测速完成：${okCount}/${ofmProfiles.length} 个模型连通正常`);
      } else {
        toast.push('error', `批量测速完成：${okCount} 连通，${failCount} 失败`);
      }
    } finally {
      setBatchTesting(false);
    }
  };

  const activateProfile = async (profile: Profile) => {
    setActivatingId(profile.id);
    try {
      await request('profile.activate', {
        profileId: profile.id,
        ...(profile.revision !== undefined ? { revision: profile.revision } : {}),
      });
      setActiveOverrideId(profile.id);
      toast.push('success', `已将 ${profile.modelId} 设为默认模型`);
    } catch (error) {
      toast.push('error', `切换默认模型失败：${errorMessage(error)}`);
    } finally {
      setActivatingId(null);
    }
  };

  const evolveCommand = useMemo(() => {
    const modelArg = evolveModel || '<single-model-id>';
    const runner = prefs.protocol === 'anthropic-compatible' ? 'anthropic' : 'openai';
    const propArg = evolveProposal.trim() || '<proposalId>';
    const suiteArg = evolveSuite.trim() || 'suite.json';
    const candArg = ['1', '2', '3'].includes(evolveCandidates) ? evolveCandidates : '3';
    return [
      `$env:OFM_API_KEY = "<你的 OFM 转发密钥>"`,
      `axis-skills evolve run --proposal ${propArg} --suite ${suiteArg} \``,
      `  --runner ${runner} --base-url ${activeEndpoint} --model ${modelArg} \``,
      `  --api-key-env OFM_API_KEY --candidates ${candArg} --micros-per-token 0`,
    ].join('\n');
  }, [activeEndpoint, evolveCandidates, evolveModel, evolveProposal, evolveSuite, prefs.protocol]);

  const copyCommand = async () => {
    try {
      await navigator.clipboard.writeText(evolveCommand);
      setCopiedCmd(true);
      toast.push('success', '已复制演化命令到剪贴板');
      window.setTimeout(() => setCopiedCmd(false), 1800);
    } catch {
      toast.push('error', '复制失败，请手动选中命令文本复制');
    }
  };

  const statusTone = probe === 'loading'
    ? ''
    : probe?.status === 'READY'
      ? 'ready'
      : probe?.status === 'AUTH_REQUIRED'
        ? 'auth'
        : probe?.status === 'OFFLINE'
          ? 'offline'
          : '';

  const statusText = probe === 'loading'
    ? '正在检测本地网关…'
    : probe?.status === 'READY'
      ? `监听就绪 ${probe.port}`
      : probe?.status === 'AUTH_REQUIRED'
        ? `需要密钥 ${probe.port}`
        : probe?.status === 'OFFLINE'
          ? `未监听 ${probe.port}`
          : '等待检测';

  return (
    <section className="set-section ofm-section" aria-label="OFM 网关">
      <div className="ofm-head-bar">
        <SectionHeader
          icon={Radio}
          title="OFM 本地网关"
          description="对接本机 DSH 的 Our Free Model 转发服务或 OFM 独立服务：浏览 170+ 模型车道、一键接入测速，并联动 axis-skills 零费用演化。不读取也不修改 ~/.dsh/ 配置与凭据。"
        />
        <div className="ofm-head-actions">
          <button
            type="button"
            className="button"
            disabled={probe === 'loading' || fetchState === 'loading'}
            onClick={() => void probeAndRefresh(true)}
          >
            {probe === 'loading' || fetchState === 'loading'
              ? <LoaderCircle size={14} className="spin" aria-hidden />
              : <RefreshCw size={14} aria-hidden />}
            检测并刷新
          </button>
          <button
            type="button"
            className="button"
            title="前往 DSH 管理 10 渠道登录、签到、用量热力图与路由链"
            onClick={() => openExternalUrl(prefs.dshConsoleUrl)}
          >
            <ExternalLink size={14} aria-hidden />
            打开 DSH 管理台
          </button>
        </div>
      </div>

      {/* 顶部网关总控卡 */}
      <div className="set-card ofm-hero-card" aria-label="OFM 网关状态与切换">
        <div className="ofm-hero-top">
          <span className={`ofm-status-badge ${statusTone}`} role="status">
            <span className="ofm-status-dot" aria-hidden />
            {statusText}
            {probe && probe !== 'loading' && probe.latencyMs ? ` (${probe.latencyMs}ms)` : ''}
          </span>

          <div className="ofm-source-switch" role="group" aria-label="网关来源切换">
            <button
              type="button"
              className="ofm-source-btn"
              aria-pressed={prefs.sourceMode === 'dsh'}
              onClick={() => updatePrefs({ sourceMode: 'dsh' })}
            >
              DSH 转发 (18899)
            </button>
            <button
              type="button"
              className="ofm-source-btn"
              aria-pressed={prefs.sourceMode === 'standalone'}
              onClick={() => updatePrefs({ sourceMode: 'standalone' })}
            >
              独立版 (18900)
            </button>
            <button
              type="button"
              className="ofm-source-btn"
              aria-pressed={prefs.sourceMode === 'custom'}
              onClick={() => updatePrefs({ sourceMode: 'custom' })}
            >
              自定义端口
            </button>
          </div>
        </div>

        {/* 4 项核心指标条 */}
        <div className="ofm-metrics-grid" aria-label="网关指标概览">
          <div className="ofm-metric-tile">
            <span className="ofm-metric-label">本地端点</span>
            <span className="ofm-metric-value">
              {probe && probe !== 'loading' && probe.reachable
                ? `${probe.latencyMs ?? 1} ms`
                : probe === 'loading' ? '检测中' : '离线'}
            </span>
            <span className="ofm-metric-sub" title={activeEndpoint}>{activeEndpoint}</span>
          </div>

          <button
            type="button"
            className="ofm-metric-tile clickable"
            onClick={() => setActiveTab('pool')}
          >
            <span className="ofm-metric-label">已发现模型</span>
            <span className="ofm-metric-value">{models.length}</span>
            <span className="ofm-metric-sub">
              {comboCount > 0 ? `含 ${comboCount} 条 combo 路由链` : excludedCount > 0 ? `已跳过 ${excludedCount} 项异常条目` : '点击浏览全部车道'}
            </span>
          </button>

          <button
            type="button"
            className="ofm-metric-tile clickable"
            onClick={() => setActiveTab('connected')}
          >
            <span className="ofm-metric-label">已接入 OFM 模型</span>
            <span className="ofm-metric-value">{ofmProfiles.length}</span>
            <span className="ofm-metric-sub">
              {ofmProfiles.some((p) => p.id === activeProfileId) ? '已设默认对话模型' : '点击批量测速或切换默认'}
            </span>
          </button>

          <div className="ofm-metric-tile">
            <span className="ofm-metric-label">Axis 活跃槽位</span>
            <span className="ofm-metric-value">{totalSlotsUsed} / {MAX_ACTIVE_PROFILES}</span>
            <div className="ofm-quota-track" aria-hidden>
              <div
                className={`ofm-quota-fill${remainingSlots === 0 ? ' full' : remainingSlots <= 5 ? ' warn' : ''}`}
                style={{ width: `${quotaRatio}%` }}
              />
            </div>
          </div>
        </div>

        {/* 密钥与协议精简条 */}
        {savedRefConfigured && !keyEditorOpen && !apiKey.trim() && prefs.sourceMode !== 'custom' ? (
          <div className="ofm-key-bar">
            <span className="ofm-key-bar-text">
              <KeyRound size={14} aria-hidden />
              已自动复用本机凭据库中的 OFM 转发密钥（协议：{prefs.protocol === 'anthropic-compatible' ? 'Anthropic 兼容' : 'OpenAI 兼容'}）
            </span>
            <button type="button" className="text-button" onClick={() => setKeyEditorOpen(true)}>
              更换密钥或协议
            </button>
          </div>
        ) : (
          <div className={`ofm-config-grid${prefs.sourceMode === 'custom' ? ' with-custom' : ''}`}>
            {prefs.sourceMode === 'custom' && (
              <Field label="本机回环地址">
                <TextInput
                  aria-label="OFM 自定义地址"
                  value={prefs.customEndpoint}
                  placeholder="http://127.0.0.1:18899/v1"
                  onChange={(e) => updatePrefs({ customEndpoint: e.target.value })}
                />
              </Field>
            )}
            <Field label="OFM 转发密钥（仅存 Windows 凭据库，未开认证可留空）">
              <span className="api-key-wrap">
                <TextInput
                  type={showKey ? 'text' : 'password'}
                  aria-label="OFM 转发密钥"
                  value={apiKey}
                  autoComplete="off"
                  placeholder={savedRefConfigured ? '留空沿用已存密钥，输入新值可覆盖' : '粘贴 DSH 本地转发密钥（可选）'}
                  onChange={(e) => setApiKey(e.target.value)}
                />
                <button
                  type="button"
                  className="icon-button api-key-toggle"
                  aria-label={showKey ? '隐藏 OFM 密钥' : '显示 OFM 密钥'}
                  onClick={() => setShowKey((v) => !v)}
                >
                  {showKey ? <EyeOff size={15} aria-hidden /> : <Eye size={15} aria-hidden />}
                </button>
              </span>
            </Field>
            <Field label="转发协议">
              <Select
                aria-label="OFM 转发协议"
                value={prefs.protocol}
                onChange={(e) => updatePrefs({ protocol: e.target.value as OfmProtocol })}
              >
                <option value="openai-compatible">OpenAI 兼容 (/v1)</option>
                <option value="anthropic-compatible">Anthropic 兼容 (/v1/messages)</option>
              </Select>
            </Field>
            <button
              type="button"
              className="button primary"
              disabled={probe === 'loading' || fetchState === 'loading'}
              onClick={() => void probeAndRefresh(true)}
            >
              拉取模型目录
            </button>
          </div>
        )}

        {fetchState === 'error' && fetchError && (
          <div className="api-error" role="alert">{fetchError}</div>
        )}

        {/* 离线时的三步开启引导 */}
        {probe && probe !== 'loading' && !probe.reachable && (
          <div className="ofm-offline-guide" role="status">
            <h3 className="ofm-offline-title">本机 {probe.port} 端口尚未开启本地转发</h3>
            <ol className="ofm-offline-steps">
              <li>启动 DSH 客户端或运行 <code>dsh web</code>，点击右上角「打开 DSH 管理台」。</li>
              <li>在 DSH 进入 <strong>设置 → Our Free Model → 本地转发</strong>，开启监听（默认 <code>127.0.0.1:18899</code>；OFM 独立版默认 <code>18900</code>）并复制 API Key。</li>
              <li>回到此页粘贴转发密钥（如已启用认证）并点击 <strong>检测并刷新</strong>，即可一键勾选接入模型。</li>
            </ol>
          </div>
        )}
      </div>

      {/* 三页签导航 */}
      <div className="ofm-tabs" role="tablist" aria-label="OFM 功能视图">
        <button
          type="button"
          role="tab"
          className="ofm-tab-btn"
          aria-selected={activeTab === 'pool'}
          onClick={() => setActiveTab('pool')}
        >
          <span>模型池</span>
          <span className="ofm-tab-count">{models.length}</span>
        </button>
        <button
          type="button"
          role="tab"
          className="ofm-tab-btn"
          aria-selected={activeTab === 'connected'}
          onClick={() => setActiveTab('connected')}
        >
          <span>已接入管理</span>
          <span className="ofm-tab-count">{ofmProfiles.length}</span>
        </button>
        <button
          type="button"
          role="tab"
          className="ofm-tab-btn"
          aria-selected={activeTab === 'evolve'}
          onClick={() => setActiveTab('evolve')}
        >
          <FlaskConical size={14} aria-hidden />
          <span>Skill 演化协同</span>
        </button>
      </div>

      {/* Tab 1：模型池 */}
      {activeTab === 'pool' && (
        <div className="set-card ofm-pool-card" role="tabpanel" aria-label="OFM 模型池">
          <div className="ofm-toolbar">
            <div className="ofm-search">
              <Search size={15} aria-hidden />
              <TextInput
                type="search"
                aria-label="搜索 OFM 模型"
                placeholder={models.length > 0 ? `在 ${models.length} 个模型与路由链中搜索…` : '先检测并拉取模型目录…'}
                value={searchQuery}
                onChange={(e) => { setSearchQuery(e.target.value); setShowAllModels(false); }}
              />
            </div>
            <span className="api-models-hint" role="status">
              {models.length > 0
                ? `显示 ${visiblePool.length} / ${filteredPool.length} 项，单点即可接入 Axis`
                : '暂未拉取到模型目录'}
            </span>
          </div>

          {laneChips.length > 1 && (
            <div className="ofm-lanes" role="group" aria-label="按车道与厂商筛选">
              <button
                type="button"
                className="chip muted"
                aria-pressed={activeLane === 'ALL'}
                onClick={() => { setLaneFilter('ALL'); setShowAllModels(false); }}
              >
                全部 {models.length}
              </button>
              {laneChips.map(([vendor, count]) => (
                <button
                  key={vendor}
                  type="button"
                  className="chip muted"
                  aria-pressed={activeLane === vendor}
                  onClick={() => { setLaneFilter(vendor); setShowAllModels(false); }}
                >
                  {vendor} {count}
                </button>
              ))}
            </div>
          )}

          {models.length === 0 ? (
            <EmptyHint>
              {probe && probe !== 'loading' && probe.status === 'AUTH_REQUIRED'
                ? '网关已监听但需要认证密钥：请在上方粘贴 OFM 转发密钥后点击「拉取模型目录」。'
                : '尚未获取到模型目录。开启本地转发后点击「检测并刷新」即可浏览 170+ 模型。'}
            </EmptyHint>
          ) : filteredPool.length === 0 ? (
            <EmptyHint>当前筛选条件下没有匹配的模型。</EmptyHint>
          ) : (
            <div className="ofm-model-list" role="list" aria-label="OFM 模型列表">
              {visiblePool.map(({ id: modelId, vendor, combo }) => {
                const connected = connectedByModel.get(modelId);
                const isDefault = !!connected && connected.id === activeProfileId;
                const isBusy = !!busyModels[modelId];
                const testState = connected ? tests[connected.id] : undefined;
                const ctxLabel = formatContextK(metadataMap[modelId]?.contextWindow);

                return (
                  <div
                    key={modelId}
                    role="listitem"
                    className={`ofm-model-row${connected ? ' connected' : ''}`}
                  >
                    <div className="ofm-model-main">
                      <div className="ofm-model-id-row">
                        <code className="ofm-model-id" title={modelId}>{modelId}</code>
                        {isDefault && <span className="chip set-inline-chip ofm-chip-default">当前默认</span>}
                        {connected && !isDefault && <span className="chip set-inline-chip ofm-chip-connected">已接入</span>}
                      </div>
                      <div className="ofm-model-meta">
                        <span className={`chip set-inline-chip${combo ? ' ofm-chip-combo' : ' muted'}`}>{vendor}</span>
                        {ctxLabel && <span className="chip muted set-inline-chip">{ctxLabel} 上下文</span>}
                        {testState === 'pending' && <span className="chip muted set-inline-chip">测速中…</span>}
                        {testState && testState !== 'pending' && (
                          <span className={`chip set-inline-chip ${testState.ok ? 'ofm-chip-connected' : 'muted'}`}>
                            {testState.ok
                              ? `连通 ${testState.latencyMs ?? 0}ms`
                              : `失败：${testState.error ?? '未连通'}`}
                          </span>
                        )}
                      </div>
                    </div>

                    <div className="ofm-model-actions">
                      {connected ? (
                        <>
                          <button
                            type="button"
                            className="button"
                            disabled={testState === 'pending' || isBusy}
                            onClick={() => void testProfile(connected)}
                          >
                            {testState === 'pending'
                              ? <LoaderCircle size={13} className="spin" aria-hidden />
                              : <Zap size={13} aria-hidden />}
                            测速
                          </button>
                          <button
                            type="button"
                            className="button"
                            disabled={isDefault || activatingId === connected.id || isBusy}
                            onClick={() => void activateProfile(connected)}
                          >
                            <Star size={13} aria-hidden />
                            {isDefault ? '已默认' : '设为默认'}
                          </button>
                          <button
                            type="button"
                            className="icon-button set-danger"
                            aria-label={`移除 ${modelId}`}
                            disabled={isBusy}
                            onClick={() => void removeProfile(connected)}
                          >
                            <Trash2 size={14} aria-hidden />
                          </button>
                        </>
                      ) : (
                        <button
                          type="button"
                          className="button primary"
                          disabled={isBusy || remainingSlots <= 0}
                          title={remainingSlots <= 0 ? `已达 ${MAX_ACTIVE_PROFILES} 个连接上限` : `一键接入 ${modelId}`}
                          onClick={() => void connectModel(modelId)}
                        >
                          {isBusy ? <LoaderCircle size={13} className="spin" aria-hidden /> : <Plus size={13} aria-hidden />}
                          接入
                        </button>
                      )}
                    </div>
                  </div>
                );
              })}
              {!showAllModels && filteredPool.length > INITIAL_VISIBLE_MODELS && (
                <div className="ofm-more-row">
                  <button type="button" className="button" onClick={() => setShowAllModels(true)}>
                    展开其余 {filteredPool.length - INITIAL_VISIBLE_MODELS} 个模型
                  </button>
                </div>
              )}
            </div>
          )}
        </div>
      )}

      {/* Tab 2：已接入管理 */}
      {activeTab === 'connected' && (
        <div className="set-card ofm-pool-card" role="tabpanel" aria-label="已接入 OFM 模型">
          <div className="ofm-toolbar">
            <span className="api-models-hint">
              此处汇总所有指向本机 OFM 网关的 Axis 模型连接，可直接测速、切换默认或移出槽位。
            </span>
            <div className="ofm-head-actions">
              <button
                type="button"
                className="button"
                disabled={batchTesting || ofmProfiles.length === 0}
                onClick={() => void batchTestConnected()}
              >
                {batchTesting ? <LoaderCircle size={14} className="spin" aria-hidden /> : <Zap size={14} aria-hidden />}
                批量测速
              </button>
              {onOpenProfiles && (
                <button type="button" className="button" onClick={onOpenProfiles}>
                  高级参数编辑
                </button>
              )}
            </div>
          </div>

          {ofmProfiles.length === 0 ? (
            <EmptyHint>尚未从 OFM 网关接入任何模型。请切回「模型池」单点接入常用模型。</EmptyHint>
          ) : (
            <div className="ofm-model-list" role="list" aria-label="已接入 OFM 模型列表">
              {ofmProfiles.map((profile) => {
                const isDefault = profile.id === activeProfileId;
                const isBusy = !!busyModels[profile.modelId];
                const testState = tests[profile.id];
                const vendor = inferModelVendor(profile.modelId) ?? '其他';
                const combo = isOfmComboModel(profile.modelId);
                return (
                  <div key={profile.id} role="listitem" className="ofm-model-row connected">
                    <div className="ofm-model-main">
                      <div className="ofm-model-id-row">
                        <code className="ofm-model-id">{profile.modelId}</code>
                        {isDefault && <span className="chip set-inline-chip ofm-chip-default">当前默认</span>}
                      </div>
                      <div className="ofm-model-meta">
                        <span className={`chip set-inline-chip${combo ? ' ofm-chip-combo' : ' muted'}`}>{vendor}</span>
                        <span className="chip muted set-inline-chip">{profile.endpoint}</span>
                        {testState === 'pending' && <span className="chip muted set-inline-chip">测速中…</span>}
                        {testState && testState !== 'pending' && (
                          <span className={`chip set-inline-chip ${testState.ok ? 'ofm-chip-connected' : 'muted'}`}>
                            {testState.ok
                              ? `连通 ${testState.latencyMs ?? 0}ms`
                              : `失败：${testState.error ?? '未连通'}`}
                          </span>
                        )}
                      </div>
                    </div>
                    <div className="ofm-model-actions">
                      <button
                        type="button"
                        className="button"
                        disabled={testState === 'pending' || isBusy}
                        onClick={() => void testProfile(profile)}
                      >
                        <Zap size={13} aria-hidden />
                        测速
                      </button>
                      <button
                        type="button"
                        className="button"
                        disabled={isDefault || activatingId === profile.id || isBusy}
                        onClick={() => void activateProfile(profile)}
                      >
                        <Star size={13} aria-hidden />
                        {isDefault ? '已默认' : '设为默认'}
                      </button>
                      <button
                        type="button"
                        className="icon-button set-danger"
                        aria-label={`移除 ${profile.modelId}`}
                        disabled={isBusy}
                        onClick={() => void removeProfile(profile)}
                      >
                        <Trash2 size={14} aria-hidden />
                      </button>
                    </div>
                  </div>
                );
              })}
            </div>
          )}
        </div>
      )}

      {/* Tab 3：OFM × axis-skills 演化协同 */}
      {activeTab === 'evolve' && (
        <div className="set-card ofm-evolve-card" role="tabpanel" aria-label="OFM 与 axis-skills 演化协同">
          <div className="set-card-head">
            <h3 className="set-card-title">生成 axis-skills 零费用演化命令</h3>
            <button type="button" className="button primary" onClick={() => void copyCommand()}>
              {copiedCmd ? <Check size={14} aria-hidden /> : <Copy size={14} aria-hidden />}
              {copiedCmd ? '已复制' : '复制命令'}
            </button>
          </div>

          <div className="set-form-grid">
            <Field
              label="固定单一上游模型（已自动过滤 combo 路由链）"
              hint="科学归因要求每轮对照使用同一模型，避免 combo 自动切道污染结果。"
            >
              {singleModelsForEvolve.length > 0 ? (
                <Select
                  aria-label="演化固定模型"
                  value={evolveModel}
                  onChange={(e) => setEvolveModel(e.target.value)}
                >
                  {singleModelsForEvolve.map((id) => (
                    <option key={id} value={id}>{id}</option>
                  ))}
                </Select>
              ) : (
                <TextInput
                  aria-label="演化固定模型"
                  value={evolveModel}
                  placeholder="例如 deepseek/deepseek-v4.1-flash"
                  onChange={(e) => setEvolveModel(e.target.value)}
                />
              )}
            </Field>

            <Field label="提案 ID" hint="通过 axis-skills proposal list 查看待演化提案。">
              <TextInput
                aria-label="提案 ID"
                value={evolveProposal}
                onChange={(e) => setEvolveProposal(e.target.value)}
              />
            </Field>

            <Field label="评测集路径" hint="需包含独立 TRAIN 与 HOLDOUT 用例。">
              <TextInput
                aria-label="评测集路径"
                value={evolveSuite}
                onChange={(e) => setEvolveSuite(e.target.value)}
              />
            </Field>

            <Field label="候选变体数" hint="Phase 2.5 失败驱动多候选，最多 3 个。">
              <Select
                aria-label="候选变体数"
                value={evolveCandidates}
                onChange={(e) => setEvolveCandidates(e.target.value)}
              >
                <option value="1">1 个候选</option>
                <option value="2">2 个候选</option>
                <option value="3">3 个候选（推荐）</option>
              </Select>
            </Field>
          </div>

          <pre className="ofm-cmd-box" aria-label="生成的 PowerShell 演化命令">{evolveCommand}</pre>

          <ul className="ofm-guard-list">
            <li>在 DSH 的 Our Free Model 设置页临时关闭「省 Token 压缩（RTK / 提示词瘦身）」，确保 Skill 文本原样送入模型。</li>
            <li>始终选用固定单一模型并带 <code>--micros-per-token 0</code>，不要在留出集（HOLDOUT）评测中使用 <code>combo:*</code> 自动降级链。</li>
            <li>渠道账号登录、每日签到、用量热力图与路由链编排仍由 DSH 管理台统一负责，Axis 仅作为外部 HTTP 客户端调用。</li>
          </ul>
        </div>
      )}
    </section>
  );
}
