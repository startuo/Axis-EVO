import { useEffect, useRef, useState } from "react";
import { Check, KeyRound, Plus, Save, Server, Wifi } from "lucide-react";
import { runtimeApi, RuntimeError, type ProfileInput, type RuntimeProfile, type RuntimeProfiles, type ProviderHistory, type ProviderTestResult, type ModelDiscovery } from "../../lib/runtime";
import { Badge, EmptyState, Field } from "../ui/Primitives";
import { RuntimeProviderConnect, providerConnectionSummary } from './RuntimeProviderConnect';

export function RuntimeProviders({ data, token, reload, reportError, onChat }: { data: RuntimeProfiles | null; token: string; reload: () => void; reportError: (error: unknown) => void; onChat?:(profile:RuntimeProfile)=>void }) {
  const [editing, setEditing] = useState<RuntimeProfile | null>(null);
  const [form, setForm] = useState<ProfileInput | null>(null);
  const [busy, setBusy] = useState("");
  const [notice, setNotice] = useState("");
  const [history, setHistory] = useState<ProviderHistory | null>(null);
  const [testResult, setTestResult] = useState<ProviderTestResult | null>(null);
  const [discovery, setDiscovery] = useState<ModelDiscovery | null>(null);
  const mounted = useRef(true);
  const viewEpoch = useRef(0);
  const pending = useRef(false);
  useEffect(() => { mounted.current = true; return () => { mounted.current = false; }; }, []);
  useEffect(() => {
    const refreshed = data?.profiles.find((profile) => profile.id === editing?.id && profile.revision === editing?.revision);
    if (refreshed && refreshed !== editing) setEditing(refreshed);
  }, [data, editing]);
  function fresh() { viewEpoch.current++; setEditing(null); setHistory(null); setTestResult(null); setDiscovery(null); setForm({ name: "", protocol: "openai-compatible", endpoint: data?.endpoints[0] ?? "", modelId: "", credentialRef: data?.credentialRefs[0]?.id ?? "", timeout: 30 }); setNotice(""); }
  function edit(profile: RuntimeProfile) { viewEpoch.current++; setEditing(profile); setHistory(null); setTestResult(null); setDiscovery(null); setForm({ name: profile.name, protocol: profile.protocol, endpoint: profile.endpoint, modelId: profile.modelId, credentialRef: profile.credentialRef, timeout: profile.timeout }); setNotice(""); }
  async function perform(action: string, operation: (current: () => boolean) => Promise<unknown>, message: string) {
    if (pending.current) return;
    pending.current = true;
    const requestedView = viewEpoch.current;
    const current = () => mounted.current && viewEpoch.current === requestedView;
    setBusy(action); setNotice("");
    try { await operation(current); if (mounted.current) { if (current()) setNotice(message); reload(); } }
    catch (error) {
      if (mounted.current && error instanceof RuntimeError && error.code === 'PROVIDER_REVISION_CHANGED') reload();
      if (current()) reportError(error);
    }
    finally { pending.current = false; if (mounted.current) setBusy(""); }
  }
  if (!data) return <EmptyState title="正在读取模型配置">只读取后端管理的非秘密元数据。</EmptyState>;
  const modern=!!data.credentialEnrollment;
  const field = (key: keyof ProfileInput, value: string | number) => { viewEpoch.current++; setNotice(''); setForm((current) => current ? { ...current, [key]: value } : current); };
  const gateways = data.localGateways ?? [];
  const local = form?.protocol === 'local-gateway';
  const endpoints = local ? gateways.map(item => item.endpoint) : data.endpoints;
  const models = gateways.find(item => item.endpoint === form?.endpoint)?.modelIds ?? [];
  const dirty = !!editing && !!form && (Object.keys(form) as (keyof ProfileInput)[]).some(key => form[key] !== editing[key]);
  const matches = (result: ProviderTestResult | ModelDiscovery | null) => result?.id === editing?.id && result?.revision === editing?.revision && result?.configSha256 === editing?.configSha256;
  return <div className="runtime-settings-page">
    <div className="runtime-page-heading">{!modern&&<span className="page-eyebrow">模型与连接</span>}<h1>{modern?'模型设置':'Provider 配置'}</h1>{!modern&&<p>配置保存在本地后端。每次修改创建独立版本，既有线程继续使用原始快照。</p>}</div>
    <div className="runtime-provider-layout"><section className="runtime-provider-list"><div className="section-heading"><h2>已配置的模型</h2><button className="icon-button" aria-label="新增真实模型配置" onClick={()=>{if(modern){viewEpoch.current++;setEditing(null);setForm(null);setNotice("");}else fresh();}}><Plus size={17} /></button></div>
      {!data.profiles.length && <EmptyState title={modern?'尚未连接模型':'尚无 Provider'}>{modern?'在连接面板中选择服务。':'新建配置，选择后端允许的 Endpoint 与凭据引用。'}</EmptyState>}
      {data.profiles.map((profile) => <button className={`runtime-provider-row ${editing?.id === profile.id ? "active" : ""}`} key={`${profile.id}@${profile.revision}`} onClick={() => edit(profile)}><Server size={17} /><span><strong>{profile.name}</strong><small>{profile.modelId}，r{profile.revision}</small><span className="runtime-provider-status"><Badge tone={profile.credentialConfigured ? "neutral" : "warning"}>{profile.credentialConfigured ? "API Key 已配置" : "未配置 API Key"}</Badge>{data.activeProfileId === profile.id && <span className="caption">当前默认</span>}</span></span></button>)}
      <div className="notice"><KeyRound size={16} /><span>{modern?'API Key 由后端安全保存，不写入对话或配置版本。':'这里只选择后端凭据引用。API Key 不进入浏览器状态、存储或历史事件。'}</span></div>
    </section><section className="runtime-provider-detail">{modern&&editing&&<section className="provider-current" aria-label="当前模型配置"><h2>{editing.name}</h2><p>{editing.modelId}</p><p className="caption">{editing.credentialConfigured?'API Key 已配置':'未配置 API Key'}，{editing.testStatus==='CONNECTED'?'此版本曾通过连接测试':editing.testStatus==='FAILED'?'最近一次连接失败':'尚未测试连接'}</p><div className="form-actions"><button type="button" className="button secondary" disabled={!!busy||dirty||!editing.credentialConfigured} onClick={()=>void perform('test',async current=>{const result=await runtimeApi.testProfile(editing,token);if(current())setTestResult(result);},'连接测试已结束。')}>{busy==='test'?'正在测试…':'测试连接'}</button><button type="button" className="button primary" disabled={!!busy||dirty||!editing.credentialConfigured||editing.testStatus!=='CONNECTED'} onClick={()=>void perform('chat',async current=>{const selected=await runtimeApi.activateProfile(editing,token);if(current())onChat?.(selected);},'已选择模型。')}>使用此模型对话</button></div>{dirty&&<p role="status">先保存修改后的版本，再测试连接。</p>}{testResult&&matches(testResult)&&<p role="status">{providerConnectionSummary(testResult)}</p>}</section>}{modern&&!form&&<RuntimeProviderConnect data={data} token={token} reload={reload} reportError={reportError} onChat={onChat}/>}<details open={!modern} className="provider-advanced-editor"><summary hidden={!modern}>高级配置与版本历史</summary>{modern&&!form&&<button type="button" className="button secondary" onClick={fresh}>手动配置已授权端点</button>}{!form ? !modern&&<EmptyState title="选择或新建配置">查看精确版本、测试记录与连接参数。</EmptyState> : <form onSubmit={(event) => { event.preventDefault(); void perform("save", async (current) => { const saved = await runtimeApi.saveProfile(form, token, editing); if (current()) edit(saved); return saved; }, "配置版本已保存。请选择新版本后再进行测试或规划。"); }}>
      <div className="section-heading"><h2>{editing ? "创建配置新版本" : "新建配置"}</h2><Badge>{editing ? `基于 r${editing.revision}` : "NEW PROFILE"}</Badge></div>
      <label>配置名称<input aria-label="真实配置名称" required maxLength={80} value={form.name} onChange={(event) => field("name", event.target.value)} /></label>
      <label>连接类别<select aria-label="真实Provider协议" value={form.protocol} onChange={(event) => { const protocol = event.target.value as ProfileInput['protocol']; viewEpoch.current++; setForm(current => current ? { ...current, protocol, endpoint: protocol === 'local-gateway' ? gateways[0]?.endpoint ?? '' : data.endpoints[0] ?? '', modelId: '' } : current); }}><option value="openai-compatible">公网，Chat Completions 兼容</option><option value="deepseek-compatible">公网，DeepSeek 兼容</option><option value="local-gateway" disabled={!gateways.length}>Local Gateway，管理员授权的本机网关</option></select></label>
      {!gateways.length && <p className="caption">本地网关未启用。管理员可在 Runtime 配置中登记明确的 loopback 端口和模型；不影响官方 Provider。</p>}
      <label>允许的 Endpoint<select aria-label="真实Endpoint" value={form.endpoint} required onChange={(event) => { field("endpoint", event.target.value); if (local) field('modelId', ''); }}><option value="" disabled>请选择后端允许的地址</option>{endpoints.map((endpoint) => <option value={endpoint} key={endpoint}>{endpoint}</option>)}</select></label>
      <label>模型 ID{local ? <select aria-label="真实模型ID" required value={form.modelId} onChange={(event) => field('modelId', event.target.value)}><option value="" disabled>选择管理员允许的精确模型</option>{models.map(model => <option key={model} value={model}>{model}</option>)}</select> : <input aria-label="真实模型ID" required maxLength={120} value={form.modelId} onChange={(event) => field("modelId", event.target.value)} />}</label>
      {local && <p className="caption">网关由你在本机单独运行，Axis 不安装插件或读取其账号。模型目录只说明被发现；可用性需要单独测试。</p>}
      <label>后端凭据引用<select aria-label="后端凭据引用" required value={form.credentialRef} onChange={(event) => field("credentialRef", event.target.value)}><option value="" disabled>请选择凭据引用</option>{data.credentialRefs.map((ref) => <option value={ref.id} key={ref.id}>{ref.id}，{ref.configured ? "已配置" : "未配置"}</option>)}</select></label>
      <label>超时（秒）<input aria-label="真实连接超时" type="number" min={1} max={300} value={form.timeout} required onChange={(event) => field("timeout", Number(event.target.value))} /></label>
      <details><summary>技术参数与证据边界</summary><p className="caption">Reasoning / Retry：当前适配器不支持，不会发送这些参数。没有自动重试。</p><p className="caption">实际 Wire：model 使用上述精确 ID，stream=false，n=1。未发送 thinking、reasoning_effort 或 max_tokens；Provider 自身默认值仍可能生效，不能据此声称关闭思考或启用 Max。</p><p className="caption">发现模型 → 连接响应 → Core 接受计划 → 批准后执行。后两项请在对应对话轮次查看独立证据。</p></details>
      {dirty && <p className="runtime-notice" role="status">有未保存修改。先保存新版本，再测试或发现模型；历史版本保持原样。</p>}
      <div className="form-actions"><button className="button primary" disabled={!!busy || !endpoints.length || !data.credentialRefs.length}><Save size={15} />{busy === "save" ? "正在保存…" : "保存配置版本"}</button></div>
      {editing && <div className="runtime-provider-record"><Field label="配置 SHA-256" value={editing.configSha256} copy /><Field label="本版本测试状态" value={editing.testStatus} /><Field label="测试时间" value={editing.testedAt ?? "未测试"} /><div className="form-actions"><button className="button secondary" type="button" disabled={!!busy || dirty || !editing.credentialConfigured} onClick={() => void perform("test", async (current) => { const result = await runtimeApi.testProfile(editing, token); if (current()) setTestResult(result); }, "连接测试不等于计划通过或执行完成。")}><Wifi size={15} />{busy === "test" ? "正在发送测试请求…" : "测试此版本连接"}</button>{editing.protocol === 'local-gateway' && <button className="button secondary" type="button" disabled={!!busy || dirty || !editing.credentialConfigured} onClick={() => void perform('models', async (current) => { const found = await runtimeApi.discoverModels(editing, token); if (current()) setDiscovery(found); }, '模型发现完成；未修改已保存版本或生成计划。')}>{busy === 'models' ? '正在发现…' : '发现此版本的模型'}</button>}<button className="button secondary" type="button" disabled={!!busy || dirty} onClick={() => void perform("activate", () => runtimeApi.activateProfile(editing, token), "已设置默认配置；历史线程的模型快照未改变。")}><Check size={15} />设为默认配置</button></div><p className="caption">连接测试会向该 Endpoint 发送一次真实模型请求。成功仅表示本次连接响应，不证明任务或工具成功。</p>
        {testResult && matches(testResult) && !dirty && <p className={testResult.testStatus === "CONNECTED" ? "runtime-notice" : "runtime-error"} role="status">r{testResult.revision}，{testResult.testStatus === 'CONNECTED' ? '连接响应已验证' : '连接失败'}，{testResult.category}{testResult.httpStatus !== null ? `，HTTP ${testResult.httpStatus}` : ''}</p>}
        {discovery && matches(discovery) && !dirty && <div className="runtime-notice" role="status"><span>已发现 {discovery.modelIds.length} 个允许的模型；过滤 {discovery.excludedCount} 个未授权条目。{discovery.modelIds.length === 0 ? '当前网关没有返回允许的模型。' : discovery.modelIds.join('，')} 发现不代表规划或执行已验证。</span></div>}
      </div>}
      {editing && <section className="runtime-provider-history"><button className="button secondary" type="button" disabled={!!busy} onClick={() => void perform("history", async (current) => { const value = await runtimeApi.profileHistory(editing.id); if (current()) setHistory(value); }, "只读版本历史已加载。")}>查看不可变版本历史</button>
        {history?.profileId === editing?.id && <><h3>版本历史，{history.revisions.length}</h3>{history.revisions.map((revision) => <details key={revision.revision}><summary>r{revision.revision}，{revision.modelId}，{revision.testStatus}</summary><Field label="配置 SHA-256" value={revision.configSha256} copy /><Field label="Endpoint" value={revision.endpoint} /><Field label="凭据状态" value={revision.credentialConfigured ? "已配置" : "未配置"} /><Field label="Socket timeout" value={`${revision.timeout}s`} /><p className="caption">历史版本只读，既有任务继续绑定此版本。</p></details>)}</>}
      </section>}
    </form>}</details></section></div>
    {notice && <p className="runtime-notice" role="status">{notice}</p>}
  </div>;
}
