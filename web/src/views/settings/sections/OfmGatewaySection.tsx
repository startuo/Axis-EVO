/**
 * OFM 本地网关专属支持页（类 DSH 插件体验，外部松耦合 HTTP 适配）：
 * - 自动并行扫描本机 4 个标准 OFM 端口（18899 免费车道 / 8326 渠道网关 / 18326 局域网中继 / 18900 独立版）
 * - 打开页面自动选中在线通道，自动复用对应端口加密保存的 Windows 凭据引用并拉取模型目录
 * - 支持 Electron 一键拉起本机已安装的 OFM 独立版客户端；绝不读写 ~/.dsh/ 配置与凭据
 */
import { useCallback, useEffect, useMemo, useRef, useState } from 'react';
import type { Profile, ProviderProtocol, Settings } from '@axis/protocol';
import {
  Check, ChevronDown, ChevronRight, Copy, ExternalLink, Eye, EyeOff, FlaskConical, KeyRound,
  LoaderCircle, Play, Plus, Radio, RefreshCw, Search, Star, Trash2, Zap,
} from 'lucide-react';
import { useToast } from '../../../components/Toasts';
import { getAxisDesktop } from '../../../lib/desktopBridge';
import {
  formatContextK, formatOfmProfileName, inferModelVendor, isLoopbackEndpoint,
  isOfmComboModel, isOfmGatewayEndpoint, normalizeEndpoint, resolveOfmChannel,
} from '../../../lib/providers';
import { diagnosticFromError, diagnosticMessage, type ModelMetadata, type ProviderCatalog } from '../native';
import { EmptyHint, Field, SectionHeader, Select, TextInput } from '../ui';
import './ofmGateway.css';

type RequestFn = <T = unknown>(method: string, params?: Record<string, unknown>) => Promise<T>;
type ChannelId = 'dsh-free' | 'dsh-channels' | 'dsh-relay' | 'standalone';
type SourceMode = ChannelId | 'custom';
type OfmTab = 'pool' | 'connected' | 'evolve';
type PoolGroupMode = 'channel' | 'vendor';
type OfmProtocol = Extract<ProviderProtocol, 'openai-compatible' | 'anthropic-compatible'>;

interface LocalProbeResult {
  reachable: boolean;
  status: 'READY' | 'AUTH_REQUIRED' | 'OFFLINE';
  port: number;
  httpStatus?: number | null;
  latencyMs?: number | null;
}

interface ScannedChannel extends LocalProbeResult {
  id: ChannelId;
  endpoint: string;
}

interface ScanOfmResponse {
  channels: ScannedChannel[];
  recommendedId: ChannelId | null;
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

interface SavedCredentialResult {
  credentialRef?: string;
  configured?: boolean;
}

interface OfmPrefs {
  sourceMode: SourceMode;
  customEndpoint: string;
  protocol: OfmProtocol;
  dshConsoleUrl: string;
  /** 仅保存非敏感的后端凭据引用 ID（key_...），绝不保存明文 API 密钥。 */
  portCredentialRefs: Record<string, string>;
}

interface ChannelMeta {
  id: ChannelId;
  shortLabel: string;
  port: number;
  endpoint: string;
  scope: string;
}

const OFM_CHANNEL_META: readonly ChannelMeta[] = [
  { id: 'dsh-free', shortLabel: '免费车道 18899', port: 18899, endpoint: 'http://127.0.0.1:18899/v1', scope: '免费车道 / Kilo / EAC / combo 路由链' },
  { id: 'dsh-channels', shortLabel: '渠道网关 8326', port: 8326, endpoint: 'http://127.0.0.1:8326/v1', scope: 'DSH 10 账号渠道模型（TRAE / Qoder / Cline 等）' },
  { id: 'dsh-relay', shortLabel: '中继 18326', port: 18326, endpoint: 'http://127.0.0.1:18326/v1', scope: 'DSH 渠道网关局域网中继' },
  { id: 'standalone', shortLabel: '独立版 18900', port: 18900, endpoint: 'http://127.0.0.1:18900/v1', scope: 'OFM 独立桌面端全套免费与账号模型' },
];

const CHANNEL_BY_ID = Object.fromEntries(OFM_CHANNEL_META.map((c) => [c.id, c])) as Record<ChannelId, ChannelMeta>;
const PREFS_KEY = 'axis.ofm.prefs.v1';
const DEFAULT_DSH_CONSOLE = 'http://127.0.0.1:3080';
const OFM_RELEASES_URL = 'https://github.com/Ebony-Vinyl/dsh-our-free-model/releases/latest';
const MAX_ACTIVE_PROFILES = 32;
const INITIAL_VISIBLE_MODELS = 60;

const DEFAULT_PREFS: OfmPrefs = {
  sourceMode: 'dsh-free',
  customEndpoint: 'http://127.0.0.1:18899/v1',
  protocol: 'openai-compatible',
  dshConsoleUrl: DEFAULT_DSH_CONSOLE,
  portCredentialRefs: {},
};

function sanitizeSourceMode(raw: unknown): SourceMode {
  if (raw === 'dsh') return 'dsh-free';
  if (raw === 'dsh-free' || raw === 'dsh-channels' || raw === 'dsh-relay' || raw === 'standalone' || raw === 'custom') {
    return raw;
  }
  return 'dsh-free';
}

function loadPrefs(): OfmPrefs {
  try {
    const raw = localStorage.getItem(PREFS_KEY);
    if (!raw) return DEFAULT_PREFS;
    const parsed = JSON.parse(raw) as Partial<OfmPrefs>;
    const sourceMode = sanitizeSourceMode(parsed.sourceMode);
    const protocol: OfmProtocol = parsed.protocol === 'anthropic-compatible'
      ? 'anthropic-compatible'
      : 'openai-compatible';
    const customEndpoint = typeof parsed.customEndpoint === 'string' && parsed.customEndpoint.trim()
      ? parsed.customEndpoint.trim()
      : DEFAULT_PREFS.customEndpoint;
    const dshConsoleUrl = typeof parsed.dshConsoleUrl === 'string' && parsed.dshConsoleUrl.trim()
      ? parsed.dshConsoleUrl.trim()
      : DEFAULT_DSH_CONSOLE;
    const portCredentialRefs: Record<string, string> = {};
    if (parsed.portCredentialRefs && typeof parsed.portCredentialRefs === 'object') {
      for (const [k, v] of Object.entries(parsed.portCredentialRefs)) {
        if (/^[0-9]{1,5}$/.test(k) && typeof v === 'string' && /^key_[A-Za-z0-9_]{4,80}$/.test(v)) {
          portCredentialRefs[k] = v;
        }
      }
    }
    return { sourceMode, customEndpoint, protocol, dshConsoleUrl, portCredentialRefs };
  } catch {
    return DEFAULT_PREFS;
  }
}

function savePrefs(prefs: OfmPrefs): void {
  try {
    // 仅持久化非敏感本地端点、协议与凭据引用 ID，绝不保存明文 API 密钥
    localStorage.setItem(PREFS_KEY, JSON.stringify(prefs));
  } catch {
    // localStorage 不可用时静默跳过
  }
}

function errorMessage(error: unknown): string {
  return error instanceof Error ? error.message : String(error);
}

function endpointPortKey(url: string): string {
  try {
    const parsed = new URL(url.trim());
    return parsed.port || (parsed.protocol === 'https:' ? '443' : '80');
  } catch {
    return '';
  }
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

  const [channels, setChannels] = useState<Record<ChannelId, ScannedChannel | undefined>>({
    'dsh-free': undefined,
    'dsh-channels': undefined,
    'dsh-relay': undefined,
    standalone: undefined,
  });
  const [scanning, setScanning] = useState(false);
  const [autoSelectNote, setAutoSelectNote] = useState('');
  const [probe, setProbe] = useState<LocalProbeResult | 'loading' | null>(null);
  const [models, setModels] = useState<string[]>([]);
  const [metadataMap, setMetadataMap] = useState<Record<string, ModelMetadata>>({});
  const [excludedCount, setExcludedCount] = useState(0);
  const [fetchState, setFetchState] = useState<'idle' | 'loading' | 'done' | 'error'>('idle');
  const [fetchError, setFetchError] = useState('');

  const [standaloneInstalled, setStandaloneInstalled] = useState(false);
  const [launchingStandalone, setLaunchingStandalone] = useState(false);

  const [activeTab, setActiveTab] = useState<OfmTab>('pool');
  const [groupMode, setGroupMode] = useState<PoolGroupMode>('channel');
  const [laneFilter, setLaneFilter] = useState<string>('ALL');
  const [expandedChannels, setExpandedChannels] = useState<Record<string, boolean>>({});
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
  const initialScanDone = useRef(false);
  const skipNextModeEffect = useRef(false);

  const activeEndpoint = prefs.sourceMode === 'custom'
    ? prefs.customEndpoint.trim()
    : CHANNEL_BY_ID[prefs.sourceMode].endpoint;

  const activePort = endpointPortKey(activeEndpoint);

  const updatePrefs = useCallback((patch: Partial<OfmPrefs>) => {
    setPrefs((prev) => {
      const next = { ...prev, ...patch };
      savePrefs(next);
      return next;
    });
  }, []);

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

  // 按端口精确解析已加密保存的凭据引用（优先当前端口已接入连接，其次端口映射缓存）
  const resolveSavedRefForEndpoint = useCallback((endpoint: string): string | undefined => {
    const port = endpointPortKey(endpoint);
    const matchingProfile = visibleProfiles.find(
      (p) => endpointMatchesGateway(p.endpoint, endpoint)
        && p.credentialConfigured
        && (p.credentialRef ?? p.credentialEnv)
        && (p.credentialRef ?? p.credentialEnv) !== 'local_no_auth',
    );
    const candidate = matchingProfile
      ? (matchingProfile.credentialRef ?? matchingProfile.credentialEnv)
      : (port ? prefs.portCredentialRefs[port] : undefined);
    if (!candidate) return undefined;
    if (catalog?.credentialRefs.length) {
      const refEntry = catalog.credentialRefs.find((r) => r.id === candidate);
      if (refEntry && !refEntry.configured) return undefined;
    }
    return candidate;
  }, [catalog?.credentialRefs, prefs.portCredentialRefs, visibleProfiles]);

  const savedPortRef = useMemo(
    () => resolveSavedRefForEndpoint(activeEndpoint),
    [activeEndpoint, resolveSavedRefForEndpoint],
  );

  const activeProfileId = activeOverrideId ?? settings?.defaultProfileId;
  const totalSlotsUsed = visibleProfiles.length;
  const remainingSlots = Math.max(0, MAX_ACTIVE_PROFILES - totalSlotsUsed);
  const quotaRatio = Math.min(100, Math.round((totalSlotsUsed / MAX_ACTIVE_PROFILES) * 100));

  // 检测 Electron 下本机是否已安装 OFM 独立版客户端
  useEffect(() => {
    const desktop = getAxisDesktop();
    if (!desktop?.detectOfmStandalone) return;
    let active = true;
    void desktop.detectOfmStandalone().then((info) => {
      if (active) setStandaloneInstalled(info.installed);
    }).catch(() => undefined);
    return () => { active = false; };
  }, []);

  const fetchDirectory = useCallback(async (
    endpoint: string,
    epoch: number,
    options?: { apiKey?: string; credentialRef?: string; persistKeyOnSuccess?: boolean },
  ) => {
    if (!endpoint || !isLoopbackEndpoint(endpoint)) return;
    setFetchState('loading');
    setFetchError('');
    const trimmedKey = (options?.apiKey ?? apiKey).trim();
    const chosenRef = trimmedKey ? undefined : (options?.credentialRef ?? resolveSavedRefForEndpoint(endpoint));
    try {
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

      // 密钥拉取成功后自动加密存入 Windows 凭据库，下次打开即自动免密拉取
      if (trimmedKey && options?.persistKeyOnSuccess !== false) {
        const port = endpointPortKey(endpoint);
        const existingRef = port ? prefs.portCredentialRefs[port] : undefined;
        try {
          const saved = await request<SavedCredentialResult>('provider.saveCredential', {
            apiKey: trimmedKey,
            ...(existingRef ? { credentialRef: existingRef } : {}),
            label: `OFM Gateway ${port || 'local'}`,
            host: `127.0.0.1:${port || '18899'}`,
          });
          if (saved?.credentialRef && port) {
            setPrefs((prev) => {
              const next = {
                ...prev,
                portCredentialRefs: { ...prev.portCredentialRefs, [port]: saved.credentialRef! },
              };
              savePrefs(next);
              return next;
            });
            setApiKey('');
            setKeyEditorOpen(false);
            toast.push('success', `已获取 ${list.length} 个模型，密钥已加密保存至本机凭据库`);
          }
        } catch {
          // 凭据库不可用时保留本次内存会话密钥，不影响目录展示
        }
      }
    } catch (error) {
      if (epoch !== epochRef.current) return;
      setFetchState('error');
      const msg = diagnosticFromError(error) ?? errorMessage(error);
      setFetchError(msg);
      if (msg.includes('401') || msg.includes('凭据')) {
        setKeyEditorOpen(true);
      }
    }
  }, [apiKey, prefs.portCredentialRefs, prefs.protocol, request, resolveSavedRefForEndpoint, toast]);

  const probeEndpoint = useCallback(async (
    endpoint: string,
    epoch: number,
    options?: { autoFetch?: boolean; knownProbe?: LocalProbeResult },
  ) => {
    if (!endpoint || !isLoopbackEndpoint(endpoint)) {
      setProbe(null);
      setFetchState('error');
      setFetchError('仅支持本机回环 HTTP 网关地址（例如 http://127.0.0.1:18899/v1）。');
      return;
    }
    let result = options?.knownProbe;
    if (!result) {
      setProbe('loading');
      try {
        result = await request<LocalProbeResult>('provider.probeLocal', { endpoint });
      } catch (error) {
        if (epoch !== epochRef.current) return;
        setProbe(null);
        setFetchState('error');
        setFetchError(diagnosticFromError(error) ?? errorMessage(error));
        return;
      }
    }
    if (epoch !== epochRef.current) return;
    setProbe(result);
    setFetchError('');
    if (options?.autoFetch !== false && result.reachable) {
      const savedRef = resolveSavedRefForEndpoint(endpoint);
      if (result.status === 'READY' || apiKey.trim() || savedRef) {
        await fetchDirectory(endpoint, epoch, {
          credentialRef: savedRef,
          persistKeyOnSuccess: Boolean(apiKey.trim()),
        });
      } else {
        setModels([]);
        setMetadataMap({});
        setFetchState('idle');
        setKeyEditorOpen(true);
      }
    } else if (!result.reachable) {
      setModels([]);
      setMetadataMap({});
      setFetchState('idle');
    }
  }, [apiKey, fetchDirectory, request, resolveSavedRefForEndpoint]);

  const scanAndConnect = useCallback(async (allowAutoSwitch: boolean) => {
    if (skipNextModeEffect.current) {
      skipNextModeEffect.current = false;
      return;
    }
    const epoch = ++epochRef.current;
    setScanning(true);
    setProbe('loading');
    setFetchError('');
    setAutoSelectNote('');
    try {
      const scan = await request<ScanOfmResponse>('provider.scanOfm', {});
      if (epoch !== epochRef.current) return;
      const nextChannels: Record<ChannelId, ScannedChannel | undefined> = {
        'dsh-free': undefined,
        'dsh-channels': undefined,
        'dsh-relay': undefined,
        standalone: undefined,
      };
      for (const ch of scan?.channels ?? []) {
        if (ch.id in nextChannels) nextChannels[ch.id] = ch;
      }
      setChannels(nextChannels);

      let targetMode = prefs.sourceMode;
      const currentScanned = targetMode !== 'custom' ? nextChannels[targetMode] : undefined;
      if (allowAutoSwitch && targetMode !== 'custom' && !currentScanned?.reachable && scan?.recommendedId) {
        targetMode = scan.recommendedId;
        skipNextModeEffect.current = true;
        updatePrefs({ sourceMode: targetMode });
        const meta = CHANNEL_BY_ID[targetMode];
        setAutoSelectNote(
          targetMode === 'dsh-channels' || targetMode === 'dsh-relay'
            ? `已自动切换到在线通道「${meta.shortLabel}」；如需免费模型车道请在 DSH「免费模型 -> 本地转发」开启 18899。`
            : `已自动检测到在线通道「${meta.shortLabel}」。`,
        );
      }

      const targetEndpoint = targetMode === 'custom'
        ? prefs.customEndpoint.trim()
        : CHANNEL_BY_ID[targetMode].endpoint;
      const known = targetMode !== 'custom' ? nextChannels[targetMode] : undefined;
      await probeEndpoint(targetEndpoint, epoch, { autoFetch: true, knownProbe: known });
    } catch {
      if (epoch !== epochRef.current) return;
      // 回退单端点探测（兼容未实现 scanOfm 的测试环境）
      await probeEndpoint(activeEndpoint, epoch, { autoFetch: true });
    } finally {
      if (epoch === epochRef.current) setScanning(false);
    }
  }, [activeEndpoint, prefs.customEndpoint, prefs.sourceMode, probeEndpoint, request, updatePrefs]);

  // 首次进入自动扫描 4 端口并选中在线通道
  useEffect(() => {
    if (!initialScanDone.current) {
      initialScanDone.current = true;
      void scanAndConnect(true);
      return;
    }
    if (skipNextModeEffect.current) {
      skipNextModeEffect.current = false;
      return;
    }
    const epoch = ++epochRef.current;
    const known = prefs.sourceMode !== 'custom' ? channels[prefs.sourceMode] : undefined;
    void probeEndpoint(activeEndpoint, epoch, { autoFetch: true, knownProbe: known });
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [prefs.sourceMode, prefs.protocol]);

  const handleLaunchStandalone = async () => {
    const desktop = getAxisDesktop();
    if (!desktop?.launchOfmStandalone || launchingStandalone) return;
    setLaunchingStandalone(true);
    try {
      const res = await desktop.launchOfmStandalone();
      if (!res.launched) {
        toast.push('error', res.error ?? '无法启动 OFM 独立版');
        return;
      }
      toast.push('success', '正在启动 OFM 独立版，稍后自动扫描 18900 端口…');
      updatePrefs({ sourceMode: 'standalone' });
      window.setTimeout(() => {
        void scanAndConnect(false);
      }, 2600);
    } finally {
      setLaunchingStandalone(false);
    }
  };

  const annotated = useMemo(
    () => models.map((id) => {
      const meta = metadataMap[id];
      const channel = resolveOfmChannel(id, meta?.ownedBy);
      return {
        id,
        meta,
        channel,
        vendor: inferModelVendor(id) ?? '其他',
        combo: isOfmComboModel(id),
      };
    }),
    [metadataMap, models],
  );

  const comboCount = useMemo(() => annotated.filter((m) => m.combo).length, [annotated]);
  const hasAccountChannels = useMemo(
    () => annotated.some((m) => m.channel.accountManaged),
    [annotated],
  );

  const channelSummaryList = useMemo(() => {
    const map = new Map<string, { descriptor: ReturnType<typeof resolveOfmChannel>; count: number }>();
    for (const item of annotated) {
      const cur = map.get(item.channel.key);
      if (cur) cur.count += 1;
      else map.set(item.channel.key, { descriptor: item.channel, count: 1 });
    }
    return [...map.values()].sort((a, b) => {
      if (a.descriptor.key === 'combo') return -1;
      if (b.descriptor.key === 'combo') return 1;
      return b.count - a.count || a.descriptor.label.localeCompare(b.descriptor.label);
    });
  }, [annotated]);

  const laneChips = useMemo(() => {
    if (groupMode === 'channel') {
      return channelSummaryList.map((entry) => [entry.descriptor.key, entry.descriptor.label, entry.count] as const);
    }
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
      .slice(0, 12)
      .map(([vendor, count]) => [vendor, vendor, count] as const);
  }, [annotated, channelSummaryList, groupMode]);

  const activeLane = laneFilter !== 'ALL' && laneChips.some(([key]) => key === laneFilter) ? laneFilter : 'ALL';

  const filteredPool = useMemo(() => {
    const q = searchQuery.trim().toLowerCase();
    return annotated.filter((item) => {
      if (activeLane !== 'ALL') {
        if (groupMode === 'channel' && item.channel.key !== activeLane) return false;
        if (groupMode === 'vendor' && item.vendor !== activeLane) return false;
      }
      if (!q) return true;
      return item.id.toLowerCase().includes(q)
        || item.vendor.toLowerCase().includes(q)
        || item.channel.label.toLowerCase().includes(q)
        || item.channel.key.toLowerCase().includes(q)
        || (item.meta?.displayName?.toLowerCase().includes(q) ?? false);
    });
  }, [annotated, activeLane, groupMode, searchQuery]);

  const groupedByChannel = useMemo(() => {
    const groups = new Map<string, { descriptor: ReturnType<typeof resolveOfmChannel>; items: typeof filteredPool }>();
    for (const item of filteredPool) {
      const existing = groups.get(item.channel.key);
      if (existing) existing.items.push(item);
      else groups.set(item.channel.key, { descriptor: item.channel, items: [item] });
    }
    return [...groups.values()].sort((a, b) => {
      if (a.descriptor.key === 'combo') return -1;
      if (b.descriptor.key === 'combo') return 1;
      return b.items.length - a.items.length || a.descriptor.label.localeCompare(b.descriptor.label);
    });
  }, [filteredPool]);

  const visiblePool = showAllModels ? filteredPool : filteredPool.slice(0, INITIAL_VISIBLE_MODELS);

  const isChannelExpanded = (channelKey: string, index: number, hasConnectedInChannel: boolean): boolean => {
    if (activeLane !== 'ALL' || searchQuery.trim().length > 0 || groupedByChannel.length <= 2) return true;
    if (Object.hasOwn(expandedChannels, channelKey)) return expandedChannels[channelKey];
    return index < 2 || hasConnectedInChannel;
  };

  const toggleChannelCard = (channelKey: string, currentlyOpen: boolean) => {
    setExpandedChannels((prev) => ({ ...prev, [channelKey]: !currentlyOpen }));
  };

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
      const reuseRef = !trimmedKey ? savedPortRef : undefined;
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

  const onlineChannels = OFM_CHANNEL_META.filter((c) => channels[c.id]?.reachable);
  const standaloneOffline = !channels.standalone?.reachable;

  const statusTone = probe === 'loading' || scanning
    ? ''
    : probe?.status === 'READY'
      ? 'ready'
      : probe?.status === 'AUTH_REQUIRED'
        ? 'auth'
        : probe?.status === 'OFFLINE'
          ? 'offline'
          : '';

  const statusText = probe === 'loading' || scanning
    ? '正在扫描本机 OFM 通道…'
    : probe?.status === 'READY'
      ? `监听就绪 ${probe.port}`
      : probe?.status === 'AUTH_REQUIRED'
        ? (savedPortRef ? `在线已存密钥 ${probe.port}` : `在线需填密钥 ${probe.port}`)
        : probe?.status === 'OFFLINE'
          ? `未监听 ${probe.port}`
          : '等待检测';

  return (
    <section className="set-section ofm-section" aria-label="OFM 网关">
      <div className="ofm-head-bar">
        <SectionHeader
          icon={Radio}
          title="OFM 本地网关"
          description="自动扫描本机 DSH（免费车道 18899 / 渠道网关 8326 / 中继 18326）与 OFM 独立版（18900）。密钥加密保存于本机凭据库，下次打开自动拉取模型。"
        />
        <div className="ofm-head-actions">
          <button
            type="button"
            className="button"
            disabled={scanning || probe === 'loading' || fetchState === 'loading'}
            onClick={() => void scanAndConnect(true)}
          >
            {scanning || probe === 'loading' || fetchState === 'loading'
              ? <LoaderCircle size={14} className="spin" aria-hidden />
              : <RefreshCw size={14} aria-hidden />}
            扫描并刷新
          </button>
          {standaloneInstalled && standaloneOffline && (
            <button
              type="button"
              className="button"
              disabled={launchingStandalone}
              onClick={() => void handleLaunchStandalone()}
            >
              {launchingStandalone ? <LoaderCircle size={14} className="spin" aria-hidden /> : <Play size={14} aria-hidden />}
              启动 OFM 独立版
            </button>
          )}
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
          <span className="api-models-hint">
            {onlineChannels.length > 0
              ? `本机检测到 ${onlineChannels.length} 个在线通道`
              : '未检测到在线通道，点击下方按需切换或开启转发'}
          </span>
        </div>

        {/* 4 个固定 OFM 通道实时状态切换 + 自定义端口 */}
        <div className="ofm-source-switch" role="group" aria-label="网关来源切换">
          {OFM_CHANNEL_META.map((ch) => {
            const state = channels[ch.id];
            const dotClass = state?.status === 'READY'
              ? 'ready'
              : state?.status === 'AUTH_REQUIRED'
                ? 'auth'
                : 'offline';
            return (
              <button
                key={ch.id}
                type="button"
                className="ofm-source-btn"
                title={`${ch.endpoint}（${ch.scope}）`}
                aria-pressed={prefs.sourceMode === ch.id}
                onClick={() => { setAutoSelectNote(''); updatePrefs({ sourceMode: ch.id }); }}
              >
                <span className={`ofm-channel-dot ${dotClass}`} aria-hidden />
                {ch.shortLabel}
              </button>
            );
          })}
          <button
            type="button"
            className="ofm-source-btn"
            aria-pressed={prefs.sourceMode === 'custom'}
            onClick={() => { setAutoSelectNote(''); updatePrefs({ sourceMode: 'custom' }); }}
          >
            自定义端口
          </button>
        </div>

        {autoSelectNote && (
          <div className="ofm-scan-banner" role="status">
            <span>{autoSelectNote}</span>
          </div>
        )}

        {/* 4 项核心指标条 */}
        <div className="ofm-metrics-grid" aria-label="网关指标概览">
          <div className="ofm-metric-tile">
            <span className="ofm-metric-label">当前通道</span>
            <span className="ofm-metric-value">
              {probe && probe !== 'loading' && probe.reachable
                ? `${probe.latencyMs ?? 1} ms`
                : probe === 'loading' || scanning ? '检测中' : '离线'}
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
              {channelSummaryList.length > 0
                ? (comboCount > 0
                  ? `分属 ${channelSummaryList.length} 个渠道，含 ${comboCount} 条路由链`
                  : `分属 ${channelSummaryList.length} 个渠道${excludedCount > 0 ? `，已跳过 ${excludedCount} 项` : ''}`)
                : '点击浏览全部渠道与模型'}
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

        {/* 密钥与协议区（两行规整网格，避免自定义端口挤压截断） */}
        {savedPortRef && !keyEditorOpen && !apiKey.trim() && prefs.sourceMode !== 'custom' ? (
          <div className="ofm-key-bar">
            <span className="ofm-key-bar-text">
              <KeyRound size={14} aria-hidden />
              已自动复用端口 {activePort} 的加密凭据（协议：{prefs.protocol === 'anthropic-compatible' ? 'Anthropic 兼容' : 'OpenAI 兼容'}）
            </span>
            <button type="button" className="text-button" onClick={() => setKeyEditorOpen(true)}>
              更换密钥或协议
            </button>
          </div>
        ) : (
          <div className="ofm-config-grid">
            {prefs.sourceMode === 'custom' && (
              <div className="ofm-config-span2">
                <Field label="本机回环地址" hint="填写 OFM 转发地址，例如 http://127.0.0.1:8326/v1 或 http://127.0.0.1:18899/v1。">
                  <TextInput
                    aria-label="OFM 自定义地址"
                    value={prefs.customEndpoint}
                    placeholder="http://127.0.0.1:18899/v1"
                    onChange={(e) => updatePrefs({ customEndpoint: e.target.value })}
                  />
                </Field>
              </div>
            )}
            <Field
              label="网关密钥"
              hint="拉取成功后自动加密存入 Windows 凭据库，下次打开免填；免密端点可留空。"
            >
              <span className="api-key-wrap">
                <TextInput
                  type={showKey ? 'text' : 'password'}
                  aria-label="OFM 转发密钥"
                  value={apiKey}
                  autoComplete="off"
                  placeholder={savedPortRef ? '留空沿用已存密钥，输入新值可覆盖' : `粘贴端口 ${activePort || 'OFM'} 对应的 API Key`}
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
            <Field label="转发协议" hint="OFM 默认兼容 OpenAI；免费车道 18899 亦支持 Anthropic。">
              <div className="ofm-protocol-row">
                <Select
                  aria-label="OFM 转发协议"
                  value={prefs.protocol}
                  onChange={(e) => updatePrefs({ protocol: e.target.value as OfmProtocol })}
                >
                  <option value="openai-compatible">OpenAI 兼容 (/v1)</option>
                  <option value="anthropic-compatible">Anthropic 兼容 (/v1/messages)</option>
                </Select>
                <button
                  type="button"
                  className="button primary"
                  disabled={scanning || probe === 'loading' || fetchState === 'loading'}
                  onClick={() => {
                    if (skipNextModeEffect.current) {
      skipNextModeEffect.current = false;
      return;
    }
    const epoch = ++epochRef.current;
                    void probeEndpoint(activeEndpoint, epoch, { autoFetch: true });
                  }}
                >
                  拉取模型目录
                </button>
              </div>
            </Field>
          </div>
        )}

        {fetchState === 'error' && fetchError && (
          <div className="api-error" role="alert">{fetchError}</div>
        )}

        {/* 离线时的精准分类引导（区分 18899 免费车道 / 8326 渠道网关 / 18900 独立版） */}
        {probe && probe !== 'loading' && !probe.reachable && (
          <div className="ofm-offline-guide" role="status">
            <h3 className="ofm-offline-title">本机 {probe.port} 端口尚未监听</h3>
            <ol className="ofm-offline-steps">
              <li><strong>免费模型车道（18899）</strong>：在 DSH 的 Our Free Model 切到 <strong>「免费模型」页 → 「本地转发（OpenAI 兼容）」</strong> 开启开关并复制密钥。</li>
              <li><strong>10 账号渠道模型（8326）</strong>：在 Our Free Model 切到 <strong>「网关设置」页 → 「渠道模型网关」</strong> 开启开关并复制密钥。</li>
              <li><strong>脱离 DSH 常驻（18900）</strong>：安装并启动 OFM 官方独立版桌面端，回到此处点 <strong>扫描并刷新</strong> 即可自动连上。</li>
            </ol>
            <div className="ofm-head-actions">
              {onlineChannels.map((ch) => (
                <button
                  key={ch.id}
                  type="button"
                  className="button"
                  onClick={() => updatePrefs({ sourceMode: ch.id })}
                >
                  切换到已在线的 {ch.shortLabel}
                </button>
              ))}
              {!standaloneInstalled && (
                <button
                  type="button"
                  className="text-button"
                  onClick={() => openExternalUrl(OFM_RELEASES_URL)}
                >
                  获取 OFM 独立版安装包
                </button>
              )}
            </div>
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
                placeholder={models.length > 0 ? `按渠道名、模型 ID 或名称在 ${models.length} 项中搜索…` : '先检测并拉取模型目录…'}
                value={searchQuery}
                onChange={(e) => { setSearchQuery(e.target.value); setShowAllModels(false); }}
              />
            </div>
            <div className="ofm-view-switch" role="group" aria-label="模型分类视图">
              <button
                type="button"
                className="ofm-view-btn"
                aria-pressed={groupMode === 'channel'}
                onClick={() => { setGroupMode('channel'); setLaneFilter('ALL'); setShowAllModels(false); }}
              >
                按渠道分组
              </button>
              <button
                type="button"
                className="ofm-view-btn"
                aria-pressed={groupMode === 'vendor'}
                onClick={() => { setGroupMode('vendor'); setLaneFilter('ALL'); setShowAllModels(false); }}
              >
                按模型厂商
              </button>
            </div>
          </div>

          {groupMode === 'channel' && hasAccountChannels && (
            <p className="ofm-account-note">
              调用任意渠道卡片下的模型时，OFM 网关会自动调度你在 DSH 中已登录的对应渠道账号池并轮询余额；新增账号、每日领积分与调整账号顺序请前往 DSH 管理台。
            </p>
          )}

          {laneChips.length > 1 && (
            <div className="ofm-lanes" role="group" aria-label={groupMode === 'channel' ? '按 OFM 渠道筛选' : '按模型厂商筛选'}>
              <button
                type="button"
                className="chip muted"
                aria-pressed={activeLane === 'ALL'}
                onClick={() => { setLaneFilter('ALL'); setShowAllModels(false); }}
              >
                全部 {models.length}
              </button>
              {laneChips.map(([key, label, count]) => (
                <button
                  key={key}
                  type="button"
                  className="chip muted"
                  aria-pressed={activeLane === key}
                  onClick={() => { setLaneFilter(key); setShowAllModels(false); }}
                >
                  {label} {count}
                </button>
              ))}
            </div>
          )}

          {models.length === 0 ? (
            <EmptyHint>
              {probe && probe !== 'loading' && probe.status === 'AUTH_REQUIRED'
                ? `端口 ${probe.port} 已在线但需要认证密钥：在上方粘贴对应的 API Key 后点击「拉取模型目录」（将自动加密保存，后续免填）。`
                : '尚未获取到模型目录。开启本地转发后点击「扫描并刷新」即可自动定位并浏览模型。'}
            </EmptyHint>
          ) : filteredPool.length === 0 ? (
            <EmptyHint>当前筛选条件下没有匹配的模型。</EmptyHint>
          ) : groupMode === 'channel' ? (
            <div className="ofm-channel-groups" aria-label="按渠道分组的 OFM 模型">
              {groupedByChannel.map((group, groupIdx) => {
                const connectedInGroup = group.items.filter((item) => connectedByModel.has(item.id)).length;
                const open = isChannelExpanded(group.descriptor.key, groupIdx, connectedInGroup > 0);
                return (
                  <section
                    key={group.descriptor.key}
                    className={`ofm-channel-card${open ? ' expanded' : ''}`}
                    aria-label={group.descriptor.label}
                  >
                    <header className="ofm-channel-head">
                      <button
                        type="button"
                        className="ofm-channel-toggle"
                        aria-expanded={open}
                        onClick={() => toggleChannelCard(group.descriptor.key, open)}
                      >
                        {open ? <ChevronDown size={15} aria-hidden /> : <ChevronRight size={15} aria-hidden />}
                        <span className="ofm-channel-title">{group.descriptor.label}</span>
                        <span className="ofm-channel-sub">{group.descriptor.groupTag}</span>
                        <span className="chip muted set-inline-chip">{group.items.length} 个模型</span>
                        {connectedInGroup > 0 && (
                          <span className="chip set-inline-chip ofm-chip-connected">已接入 {connectedInGroup}</span>
                        )}
                      </button>
                      <div className="ofm-channel-actions">
                        {group.descriptor.accountManaged && (
                          <button
                            type="button"
                            className="text-button"
                            onClick={() => openExternalUrl(prefs.dshConsoleUrl)}
                          >
                            管理账号与积分
                          </button>
                        )}
                      </div>
                    </header>

                    {open && (
                      <div className="ofm-model-list" role="list" aria-label={`${group.descriptor.label} 模型列表`}>
                        {group.items.map(({ id: modelId, vendor, combo, meta }) => {
                          const connected = connectedByModel.get(modelId);
                          const isDefault = !!connected && connected.id === activeProfileId;
                          const isBusy = !!busyModels[modelId];
                          const testState = connected ? tests[connected.id] : undefined;
                          const ctxLabel = formatContextK(meta?.contextWindow);
                          const hasVision = meta?.inputModalities?.includes('image') ?? false;
                          const display = meta?.displayName && meta.displayName !== modelId ? meta.displayName : null;

                          return (
                            <div
                              key={modelId}
                              role="listitem"
                              className={`ofm-model-row${connected ? ' connected' : ''}`}
                            >
                              <div className="ofm-model-main">
                                <div className="ofm-model-id-row">
                                  {display ? (
                                    <>
                                      <span className="ofm-model-display">{display}</span>
                                      <code className="ofm-model-id subtle" title={modelId}>{modelId}</code>
                                    </>
                                  ) : (
                                    <code className="ofm-model-id" title={modelId}>{modelId}</code>
                                  )}
                                  {isDefault && <span className="chip set-inline-chip ofm-chip-default">当前默认</span>}
                                  {connected && !isDefault && <span className="chip set-inline-chip ofm-chip-connected">已接入</span>}
                                </div>
                                <div className="ofm-model-meta">
                                  <span className={`chip set-inline-chip${combo ? ' ofm-chip-combo' : ' muted'}`}>{vendor}</span>
                                  {ctxLabel && <span className="chip muted set-inline-chip">{ctxLabel} 上下文</span>}
                                  {hasVision && <span className="chip muted set-inline-chip">视觉</span>}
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
                      </div>
                    )}
                  </section>
                );
              })}
            </div>
          ) : (
            <div className="ofm-model-list" role="list" aria-label="OFM 模型列表">
              {visiblePool.map(({ id: modelId, vendor, combo, channel, meta }) => {
                const connected = connectedByModel.get(modelId);
                const isDefault = !!connected && connected.id === activeProfileId;
                const isBusy = !!busyModels[modelId];
                const testState = connected ? tests[connected.id] : undefined;
                const ctxLabel = formatContextK(meta?.contextWindow);
                const hasVision = meta?.inputModalities?.includes('image') ?? false;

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
                        <span className="chip muted set-inline-chip">{channel.label}</span>
                        <span className={`chip set-inline-chip${combo ? ' ofm-chip-combo' : ' muted'}`}>{vendor}</span>
                        {ctxLabel && <span className="chip muted set-inline-chip">{ctxLabel} 上下文</span>}
                        {hasVision && <span className="chip muted set-inline-chip">视觉</span>}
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
                const channel = resolveOfmChannel(profile.modelId);
                const combo = isOfmComboModel(profile.modelId);
                return (
                  <div key={profile.id} role="listitem" className="ofm-model-row connected">
                    <div className="ofm-model-main">
                      <div className="ofm-model-id-row">
                        <code className="ofm-model-id">{profile.modelId}</code>
                        {isDefault && <span className="chip set-inline-chip ofm-chip-default">当前默认</span>}
                      </div>
                      <div className="ofm-model-meta">
                        <span className="chip muted set-inline-chip">{channel.label}</span>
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
