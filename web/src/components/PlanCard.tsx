/** Plan item card: step list with live status icons, collapsible once complete in transcript. */
import { useState } from 'react';
import { CheckCircle2, ChevronRight, Circle, ListTodo, LoaderCircle, MinusCircle, XCircle, type LucideIcon } from 'lucide-react';
import type { Item, PlanStep } from '@axis/protocol';

const STEP_ICON: Record<PlanStep['status'], { icon: LucideIcon; cls: string }> = {
  pending: { icon: Circle, cls: 'step-pending' },
  running: { icon: LoaderCircle, cls: 'step-running' },
  done: { icon: CheckCircle2, cls: 'step-done' },
  failed: { icon: XCircle, cls: 'step-failed' },
  skipped: { icon: MinusCircle, cls: 'step-skipped' },
};

export function PlanCard({ item, collapsibleWhenDone = false }: { item: Item; collapsibleWhenDone?: boolean }) {
  const steps = item.steps ?? [];
  const done = steps.filter((s) => s.status === 'done').length;
  const allDone = steps.length > 0 && done === steps.length;
  const [open, setOpen] = useState(false);

  if (collapsibleWhenDone && allDone) {
    return (
      <div className="plan-compact">
        <button type="button" className="act-group-toggle" aria-expanded={open} onClick={() => setOpen((v) => !v)}>
          <CheckCircle2 size={13} className="act-group-icon" aria-hidden />
          <span className="act-group-summary">已完成 {done}/{steps.length} 项计划步骤</span>
          <ChevronRight size={13} className={`act-chev${open ? ' open' : ''}`} aria-hidden />
        </button>
        {open && (
          <div className="plan-steps plan-steps-compact">
            {steps.map((s) => {
              const meta = STEP_ICON[s.status];
              const Icon = meta.icon;
              return (
                <div key={s.id} className={`plan-step ${meta.cls}`}>
                  <Icon size={13} aria-hidden />
                  <span>{s.title}</span>
                </div>
              );
            })}
          </div>
        )}
      </div>
    );
  }

  return (
    <div className="card plan-card">
      <div className="tool-head plan-head">
        <ListTodo size={15} className="tool-icon" aria-hidden />
        <span className="tool-name">计划</span>
        <span className="chip muted plan-count">
          {done}/{steps.length}
        </span>
      </div>
      <div className="plan-steps">
        {steps.map((s) => {
          const meta = STEP_ICON[s.status];
          const Icon = meta.icon;
          return (
            <div key={s.id} className={`plan-step ${meta.cls}`}>
              <Icon size={14} className={s.status === 'running' ? 'spin' : undefined} aria-hidden />
              <span>{s.title}</span>
            </div>
          );
        })}
      </div>
    </div>
  );
}
