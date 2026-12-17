/**
 * Workbench top bar: workspace context, permission status and shell actions.
 */
import { Menu, PanelRight, PanelRightOpen, Search, SquarePen } from 'lucide-react';
import type { PermissionMode } from '@axis/protocol';
import type { Route } from '../hooks/useHashRoute';
import { PermissionChip } from './PermissionChip';

export interface TopBarProps {
  route: Route;
  workspaceName: string | null;
  mode: PermissionMode;
  reviewOpen: boolean;
  reviewAvailable: boolean;
  onToggleReview: () => void;
  onNewTask: () => void;
  onOpenPalette: () => void;
  onOpenDrawer: () => void;
  onCompanion?: () => void;
}

export function TopBar({
  route, workspaceName, mode, reviewOpen, reviewAvailable,
  onToggleReview, onNewTask, onOpenPalette, onOpenDrawer, onCompanion,
}: TopBarProps) {
  return (
    <header className="topbar">
      <div className="topbar-left">
        <button className="icon-button menu-btn" aria-label="打开侧栏" onClick={onOpenDrawer}>
          <Menu size={17} aria-hidden />
        </button>
        <span className="topbar-ws" title={workspaceName ?? undefined}>
          {workspaceName ?? '未选择工作区'}
        </span>
        {route !== 'work' && <PermissionChip mode={mode} interactive={false} />}
      </div>

      <div className="topbar-center">
        <button
          type="button"
          className="topbar-cmd-trigger"
          aria-label="命令面板"
          title="搜索或命令 (Ctrl+K)"
          onClick={onOpenPalette}
        >
          <Search size={13} aria-hidden />
          <span className="topbar-cmd-text">搜索或命令</span>
          <kbd className="topbar-cmd-kbd">Ctrl K</kbd>
        </button>
      </div>

      <div className="topbar-actions">
        <button className="icon-button" aria-label="新任务" title="新任务" onClick={onNewTask}>
          <SquarePen size={16} aria-hidden />
        </button>
        {onCompanion && <button className="icon-button" aria-label="切换到侧边栏模式" title="切换到侧边栏模式" onClick={onCompanion}>
          <PanelRightOpen size={16} aria-hidden />
        </button>}
        {reviewAvailable && <button
          className="icon-button"
          aria-label="切换审查面板"
          title="切换审查面板"
          aria-expanded={reviewOpen}
          onClick={onToggleReview}
        >
          <PanelRight size={16} aria-hidden />
        </button>}
      </div>
    </header>
  );
}
