import { useState } from 'react';
import { Plus, Search, X } from 'lucide-react';
import { inferModelVendor } from '../../../lib/providers';
import { TextInput } from '../ui';

export function parseModelIds(value: string): string[] {
  return value.split(/[,，\r\n]+/).map((id) => id.trim()).filter(Boolean);
}

interface ProfileModelPickerProps {
  models: string[];
  connected: ReadonlySet<string>;
  selected: string[];
  onSelect: (models: string[]) => void;
  query: string;
  onQuery: (query: string) => void;
  manualInput: string;
  onManualInput: (value: string) => void;
  remainingSlots?: number;
}

export function ProfileModelPicker({
  models, connected, selected, onSelect, query, onQuery, manualInput, onManualInput, remainingSlots,
}: ProfileModelPickerProps) {
  const [vendorFilter, setVendorFilter] = useState<string>('ALL');
  const checked = new Set(selected);
  const search = query.trim().toLowerCase();
  const annotated = models.map((id) => ({ id, vendor: inferModelVendor(id) }));

  // 超过 15 个模型（如 OFM 170+ 目录）时展示厂商聚合筛选条，方便快速定位目标模型
  const showVendorBar = annotated.length > 15;
  const vendorCounts = new Map<string, number>();
  if (showVendorBar) {
    for (const item of annotated) {
      const label = item.vendor ?? '其他';
      vendorCounts.set(label, (vendorCounts.get(label) ?? 0) + 1);
    }
  }
  const vendorChips = showVendorBar
    ? [...vendorCounts.entries()]
      .sort((a, b) => {
        if (a[0] === '路由链') return -1;
        if (b[0] === '路由链') return 1;
        return b[1] - a[1] || a[0].localeCompare(b[0]);
      })
      .slice(0, 12)
    : [];
  const activeVendor = vendorFilter !== 'ALL' && vendorCounts.has(vendorFilter) ? vendorFilter : 'ALL';

  const filtered = annotated.filter(({ id, vendor }) => {
    if (activeVendor !== 'ALL' && (vendor ?? '其他') !== activeVendor) return false;
    return id.toLowerCase().includes(search) || (vendor?.toLowerCase().includes(search) ?? false);
  });
  const unselected = filtered.map((model) => model.id).filter((id) => !connected.has(id) && !checked.has(id));
  const quotaLeft = remainingSlots === undefined ? undefined : Math.max(0, remainingSlots - selected.length);
  const canSelectBatch = quotaLeft === undefined ? unselected : unselected.slice(0, quotaLeft);
  const overQuota = quotaLeft !== undefined && unselected.length > quotaLeft;

  const add = (ids: string[]) => onSelect([...new Set([...selected, ...ids.filter((id) => !connected.has(id))])]);
  const remove = (id: string) => onSelect(selected.filter((value) => value !== id));
  const addManual = () => {
    add(parseModelIds(manualInput));
    onManualInput('');
  };

  return (
    <section className="api-span2 api-model-picker" aria-label="批量选择模型">
      {models.length > 0 && (
        <>
          <div className="api-select-tools">
            <div className="api-model-search">
              <Search size={15} aria-hidden />
              <TextInput type="search" placeholder={`在 ${models.length} 个模型中筛选…`} aria-label="筛选模型" value={query}
                onChange={(event) => onQuery(event.target.value)} />
            </div>
            <button
              type="button"
              className="button"
              disabled={canSelectBatch.length === 0}
              title={overQuota ? `剩余可接入配额 ${quotaLeft} 个，仅按配额勾选前 ${canSelectBatch.length} 项` : undefined}
              onClick={() => add(canSelectBatch)}
            >
              {overQuota && canSelectBatch.length > 0 ? `勾选前 ${canSelectBatch.length} 项` : '全选当前'}
            </button>
          </div>
          {vendorChips.length > 1 && (
            <div className="api-vendor-chips" role="group" aria-label="按厂商筛选模型">
              <button
                type="button"
                className="chip muted"
                aria-pressed={activeVendor === 'ALL'}
                onClick={() => setVendorFilter('ALL')}
              >
                全部 {annotated.length}
              </button>
              {vendorChips.map(([vendor, count]) => (
                <button
                  key={vendor}
                  type="button"
                  className="chip muted"
                  aria-pressed={activeVendor === vendor}
                  onClick={() => setVendorFilter(vendor)}
                >
                  {vendor} {count}
                </button>
              ))}
            </div>
          )}
          {quotaLeft !== undefined && annotated.length > quotaLeft && (
            <p className="api-models-hint" role="status">
              当前最多还可接入 {quotaLeft} 个活跃连接，建议按需勾选常用模型。
            </p>
          )}
          <div className="api-model-options" role="group" aria-label="模型目录">
            {filtered.length === 0 && <p className="api-models-hint">未找到匹配的模型</p>}
            {filtered.map(({ id: modelId, vendor }) => {
              const alreadyConnected = connected.has(modelId);
              return (
                <label className="api-model-option" key={modelId}>
                  <input type="checkbox" aria-label={modelId} checked={alreadyConnected || checked.has(modelId)} disabled={alreadyConnected}
                    onChange={(event) => event.target.checked ? add([modelId]) : remove(modelId)} />
                  <code title={modelId}>{modelId}</code>
                  {alreadyConnected ? <span className="chip muted">已接入</span> : vendor && <span className="api-models-hint">{vendor}</span>}
                </label>
              );
            })}
          </div>
        </>
      )}
      <div className="api-manual-models">
        <TextInput value={manualInput} placeholder="输入模型 ID，用逗号或回车添加" aria-label="模型 ID"
          onChange={(event) => onManualInput(event.target.value)} onKeyDown={(event) => {
            if (!event.nativeEvent.isComposing && (event.key === 'Enter' || [',', '，'].includes(event.key))) {
              event.preventDefault();
              addManual();
            }
          }} />
        <button type="button" className="button" disabled={!manualInput.trim()} onClick={addManual}>
          <Plus size={14} aria-hidden /> 添加
        </button>
      </div>
      {selected.length > 0 && (
        <div className="api-selection" aria-label="已选模型">
          <div className="api-select-tools">
            <span className="api-models-hint" role="status">已选 {selected.length} 个模型</span>
            <button type="button" className="text-button" onClick={() => { onSelect([]); onManualInput(''); }}>清空</button>
          </div>
          <div className="api-selected-chips">
            {selected.map((modelId) => (
              <button type="button" key={modelId} className="chip muted" aria-label={`移除 ${modelId}`} onClick={() => remove(modelId)}>
                <code>{modelId}</code><X size={12} aria-hidden />
              </button>
            ))}
          </div>
        </div>
      )}
    </section>
  );
}
