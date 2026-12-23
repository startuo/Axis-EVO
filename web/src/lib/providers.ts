/**
 * 模型提供商预设、端点归类与模型分组辅助函数（供设置页多模型接入与输入舱模型选择器共用）。
 */
import type { Profile, ProviderProtocol, ReasoningEffort } from '@axis/protocol';

export const DEFAULT_ENDPOINT = 'https://token-plan.maas.qianwenaiapi.com/compatible-mode/v1';

export interface ProviderPreset {
  label: string;
  endpoint: string;
  protocol?: ProviderProtocol;
}

export const PROVIDER_PRESETS: ProviderPreset[] = [
  { label: '千问 Token Plan (Anthropic)', endpoint: 'https://token-plan.maas.qianwenaiapi.com/apps/anthropic', protocol: 'anthropic-compatible' },
  { label: '千问兼容 (OpenAI)', endpoint: DEFAULT_ENDPOINT, protocol: 'openai-compatible' },
  { label: 'DeepSeek', endpoint: 'https://api.deepseek.com/v1', protocol: 'deepseek-compatible' },
  { label: 'OpenAI', endpoint: 'https://api.openai.com/v1', protocol: 'openai-compatible' },
  { label: 'Anthropic', endpoint: 'https://api.anthropic.com', protocol: 'anthropic-compatible' },
  { label: 'OpenRouter', endpoint: 'https://openrouter.ai/api/v1', protocol: 'openai-compatible' },
  { label: '硅基流动', endpoint: 'https://api.siliconflow.cn/v1', protocol: 'openai-compatible' },
  { label: 'Google Gemini', endpoint: 'https://generativelanguage.googleapis.com/v1beta/openai', protocol: 'openai-compatible' },
  { label: 'OFM 免费车道 (18899)', endpoint: 'http://127.0.0.1:18899/v1', protocol: 'openai-compatible' },
  { label: 'OFM 渠道网关 (8326)', endpoint: 'http://127.0.0.1:8326/v1', protocol: 'openai-compatible' },
  { label: 'OFM 独立版 (18900)', endpoint: 'http://127.0.0.1:18900/v1', protocol: 'openai-compatible' },
  { label: '本地 Ollama', endpoint: 'http://127.0.0.1:11434/v1', protocol: 'local-gateway' },
];

const OFM_GATEWAY_PORTS = new Set(['18899', '8326', '18326', '18900']);

export function isOfmGatewayEndpoint(url: string): boolean {
  try {
    const parsed = new URL(url.trim());
    return isLoopbackEndpoint(url) && OFM_GATEWAY_PORTS.has(parsed.port);
  } catch {
    return false;
  }
}

export function isOfmComboModel(modelId: string): boolean {
  return modelId.trim().toLowerCase().startsWith('combo:');
}

export function formatOfmProfileName(modelId: string): string {
  const trimmed = modelId.trim();
  if (isOfmComboModel(trimmed)) {
    return `OFM 路由链 ${trimmed.slice(6)}`;
  }
  const slash = trimmed.indexOf('/');
  const shortName = slash >= 0 ? trimmed.slice(slash + 1) : trimmed;
  return `OFM ${shortName}`.slice(0, 64);
}

export function formatContextK(tokens?: number): string | null {
  if (!tokens || !Number.isFinite(tokens) || tokens <= 0) return null;
  if (tokens >= 1_000_000) return `${(tokens / 1_000_000).toFixed(tokens % 1_000_000 === 0 ? 0 : 1)}M`;
  if (tokens >= 1024) return `${Math.round(tokens / 1024)}K`;
  return String(tokens);
}

export function isLoopbackEndpoint(url: string): boolean {
  try {
    const host = new URL(url.trim()).hostname.toLowerCase();
    return host === '127.0.0.1' || host === 'localhost' || host === '::1' || host === '[::1]';
  } catch {
    return false;
  }
}

export function inferEndpointProtocol(url: string): ProviderProtocol {
  try {
    const parsed = new URL(url.trim());
    const path = parsed.pathname.replace(/\/+$/, '').toLowerCase();
    const host = parsed.hostname.toLowerCase();
    if (host === 'api.anthropic.com' || path.includes('/anthropic') || path.endsWith('/messages')) {
      return 'anthropic-compatible';
    }
    if (host === 'api.deepseek.com') return 'deepseek-compatible';
    if (isLoopbackEndpoint(url)) return 'local-gateway';
  } catch {
    // 无法解析时回退 OpenAI 兼容协议
  }
  return 'openai-compatible';
}

const PROVIDER_HOSTS: Record<string, string> = {
  'token-plan.maas.qianwenaiapi.com': '千问 Token Plan',
  'dashscope.aliyuncs.com': '百炼 / DashScope',
  'api.deepseek.com': 'DeepSeek',
  'api.openai.com': 'OpenAI',
  'api.anthropic.com': 'Anthropic',
  'openrouter.ai': 'OpenRouter',
  'api.siliconflow.cn': '硅基流动',
  'generativelanguage.googleapis.com': 'Google Gemini',
  'api.moonshot.cn': 'Moonshot / Kimi',
  'open.bigmodel.cn': '智谱 GLM',
};

/** 标准化端点 URL（去首尾空白与末尾斜杠），用于同端点分组与去重比对。 */
export function normalizeEndpoint(url: string): string {
  const value = url.trim().replace(/\/+$/, '');
  try {
    const parsed = new URL(value);
    parsed.pathname = parsed.pathname.replace(/\/+$/, '');
    return parsed.href.replace(/\/$/, '');
  } catch {
    return value;
  }
}

/** 将端点 URL 映射为简洁可读的提供商标签。 */
export function endpointDisplayName(endpoint: string): string {
  const norm = normalizeEndpoint(endpoint);
  try {
    const parsed = new URL(norm);
    const host = parsed.hostname;
    if ((host === '127.0.0.1' || host === 'localhost') && parsed.port === '18899') return 'OFM 免费车道 (18899)';
    if ((host === '127.0.0.1' || host === 'localhost') && parsed.port === '8326') return 'OFM 渠道网关 (8326)';
    if ((host === '127.0.0.1' || host === 'localhost') && parsed.port === '18326') return 'OFM 局域网中继 (18326)';
    if ((host === '127.0.0.1' || host === 'localhost') && parsed.port === '18900') return 'OFM 独立版 (18900)';
    if ((host === '127.0.0.1' || host === 'localhost') && parsed.port === '11434') return '本地 Ollama';
    if ((host === '127.0.0.1' || host === 'localhost') && parsed.port === '9') return '离线演示';
    return (Object.hasOwn(PROVIDER_HOSTS, host) ? PROVIDER_HOSTS[host] : undefined) ?? parsed.host;
  } catch {
    return norm || '自定义端点';
  }
}

export interface OfmChannelDescriptor {
  key: string;
  label: string;
  groupTag: string;
  accountManaged: boolean;
}

const KNOWN_OFM_CHANNELS: Record<string, Omit<OfmChannelDescriptor, 'key'>> = {
  combo: { label: 'OFM 路由链', groupTag: '自动降级 / 轮询', accountManaged: false },
  'ofm-combo': { label: 'OFM 路由链', groupTag: '自动降级 / 轮询', accountManaged: false },
  workbuddy: { label: 'WorkBuddy 国际版', groupTag: '腾讯账号渠道', accountManaged: true },
  qoder: { label: 'Qoder', groupTag: '阿里系账号渠道', accountManaged: true },
  qodercn: { label: 'Qoder 中国版', groupTag: '阿里系国内站', accountManaged: true },
  trae: { label: 'TRAE', groupTag: '字节账号渠道', accountManaged: true },
  cline: { label: 'Cline', groupTag: 'Cline 账号渠道', accountManaged: true },
  lobsterai: { label: 'LobsterAI', groupTag: '有道账号渠道', accountManaged: true },
  loomy: { label: 'Loomy', groupTag: '讯飞账号渠道', accountManaged: true },
  raccoon: { label: 'Raccoon', groupTag: '商汤账号渠道', accountManaged: true },
  minimax: { label: 'MiniMax Code', groupTag: 'MiniMax 国内站', accountManaged: true },
  minimaxintl: { label: 'MiniMax 国际版', groupTag: 'MiniMax 国际站', accountManaged: true },
  zcode: { label: 'ZCode', groupTag: '智谱账号渠道', accountManaged: true },
  gemini: { label: 'Gemini Code Assist', groupTag: 'Google 账号渠道', accountManaged: true },
  opencode: { label: 'OpenCode 免费车道', groupTag: '公共免费网关', accountManaged: false },
  kilo: { label: 'Kilo 免费池', groupTag: '公共免费网关', accountManaged: false },
  eac: { label: 'EAC 协付通道', groupTag: '桌面端协付', accountManaged: true },
};

/** 优先按 OFM 返回的 owned_by 与模型 ID 渠道前缀归类，彻底消除无分类堆积。 */
export function resolveOfmChannel(modelId: string, ownedBy?: string): OfmChannelDescriptor {
  const trimmed = modelId.trim();
  if (isOfmComboModel(trimmed)) {
    return { key: 'combo', ...KNOWN_OFM_CHANNELS.combo };
  }
  const ownerKey = (ownedBy ?? '').trim().toLowerCase();
  if (ownerKey && Object.hasOwn(KNOWN_OFM_CHANNELS, ownerKey)) {
    return { key: ownerKey, ...KNOWN_OFM_CHANNELS[ownerKey] };
  }
  const slash = trimmed.indexOf('/');
  const prefix = slash > 0 ? trimmed.slice(0, slash).toLowerCase() : '';
  if (prefix && Object.hasOwn(KNOWN_OFM_CHANNELS, prefix)) {
    return { key: prefix, ...KNOWN_OFM_CHANNELS[prefix] };
  }
  if (ownerKey) {
    return { key: ownerKey, label: ownerKey, groupTag: 'OFM 渠道', accountManaged: false };
  }
  if (prefix) {
    return { key: prefix, label: prefix, groupTag: 'OFM 聚合渠道', accountManaged: false };
  }
  return { key: 'default', label: '通用通道', groupTag: 'OFM 网关', accountManaged: false };
}

/** 根据模型 ID 推断轻量厂商标签（用于多选列表快速辨识）。 */
export function inferModelVendor(modelId: string): string | null {
  const m = modelId.toLowerCase();
  if (m.startsWith('combo:')) return '路由链';
  if (m.includes('deepseek')) return 'DeepSeek';
  if (m.includes('qwen') || m.includes('qwq')) return 'Qwen';
  if (m.includes('claude')) return 'Claude';
  if (m.includes('gpt') || m.startsWith('openai/') || /(^|\/)o[134](-|$)/.test(m)) return 'OpenAI';
  if (m.includes('gemini')) return 'Gemini';
  if (m.includes('glm') || m.includes('zcode')) return 'GLM';
  if (m.includes('kimi') || m.includes('moonshot')) return 'Kimi';
  if (m.includes('llama')) return 'Llama';
  if (m.includes('mistral') || m.includes('codestral')) return 'Mistral';
  if (m.includes('minimax')) return 'MiniMax';
  if (m.includes('grok')) return 'Grok';
  if (m.includes('doubao') || m.includes('seed-')) return '豆包';
  if (m.includes('hunyuan')) return '混元';
  if (m.includes('step')) return '阶跃';
  if (m.includes('mimo')) return 'MiMo';
  if (m.includes('nemotron') || m.includes('nvidia')) return 'NVIDIA';
  if (m.includes('cohere') || m.includes('command-')) return 'Cohere';
  if (m.includes('opencode') || m.includes('kilo')) return '免费车道';
  return null;
}

export interface ProfileGroup {
  key: string;
  endpoint: string;
  label: string;
  profiles: Profile[];
}

/** 按标准化端点对已接入模型分组，保留首次出现顺序。 */
export function groupProfilesByEndpoint(profiles: Profile[]): ProfileGroup[] {
  const map = new Map<string, ProfileGroup>();
  for (const p of profiles) {
    const key = normalizeEndpoint(p.endpoint);
    let group = map.get(key);
    if (!group) {
      group = {
        key,
        endpoint: p.endpoint,
        label: endpointDisplayName(p.endpoint),
        profiles: [],
      };
      map.set(key, group);
    }
    group.profiles.push(p);
  }
  return [...map.values()];
}

export function defaultProfileEffort(profile?: Profile | null): ReasoningEffort {
  return profile?.reasoningEffort ?? 'off';
}

const optionKeys = ['contextWindow', 'maxOutputTokens', 'reasoningEffort', 'promptCache', 'proxy'] as const;
export type ProfileOptions = Pick<Profile, typeof optionKeys[number]>;

/** Both editors send full replacements. Explicit null clears a limit or selects a direct connection. */
export function profileOptions(previous: ProfileOptions | undefined, changes: Record<string, unknown>) {
  const options: Record<string, unknown> = {};
  for (const key of optionKeys) {
    const value = key in changes ? changes[key] : previous?.[key];
    if (value !== undefined && (value !== null || key === 'proxy')) options[key] = value;
  }
  return options;
}
