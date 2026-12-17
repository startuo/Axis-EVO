/**
 * Axis-Evo Extreme application shell: icon rail + thread sidebar + top bar +
 * hash-routed views + status bar, connection banner, bootstrap gate, toasts and
 * a ⌘K command palette. Work is the single primary surface (chat is folded in).
 */
import { Activity, lazy, Suspense, useCallback, useEffect, useMemo, useRef, useState } from 'react';
import { AnimatePresence, motion, useReducedMotion } from 'framer-motion';
import { LoaderCircle } from 'lucide-react';
import type { Session } from '@axis/protocol';
import { BrandMark } from './components/BrandMark';
import { createComposerDrafts } from './components/Composer';
import { ConnectionBanner } from './components/ConnectionBanner';
import { AppErrorBoundary } from './components/ErrorBoundary';
import { Sidebar } from './components/Sidebar';
import { StatusBar } from './components/StatusBar';
import { TopBar } from './components/TopBar';
import { ToastProvider, useToast } from './components/Toasts';
import { TooltipProvider } from './components/ui/tooltip';
import { useBootstrap } from './hooks/useBootstrap';
import { useHashRoute } from './hooks/useHashRoute';
import { useProfiles } from './hooks/useProfiles';
import { useSessions } from './hooks/useSessions';
import { useSocketEvent, useSocketStatus } from './hooks/useSocket';
import { useAppearance } from './hooks/useTheme';
import { useWorkspaces } from './hooks/useWorkspaces';
import { fadeIn, motionProps, transitionFast } from './lib/motion';
import { getAxisDesktop } from './lib/desktopBridge';
import { socket } from './lib/socket';
import { THESIS_LOCK_EVENT, THESIS_SESSION_KEY } from './lib/thesisSession';
import type { WorkSelection } from './views/work/useWorkData';
import { WorkView } from './views/work/WorkView';
import './styles/app.css';
import './styles/chat.css';

const SIDEBAR_COLLAPSED_KEY = 'axis.sidebar.collapsed.v1';
const Companion = lazy(() => import('./views/companion/Companion'));
const CommandPalette = lazy(() => import('./components/CommandPalette').then(module => ({ default: module.CommandPalette })));
const HalftoneCloudCanvas = lazy(() => import('./components/HalftoneCloudCanvas').then(module => ({ default: module.HalftoneCloudCanvas })));
const SettingsView = lazy(() => import('./views/settings/SettingsView').then(module => ({ default: module.SettingsView })));
const SkillsView = lazy(() => import('./views/skills/SkillsView').then(module => ({ default: module.SkillsView })));
const MemoryView = lazy(() => import('./views/memory/MemoryView'));
const InstructionsEditor = lazy(() => import('./views/settings/InstructionsEditor'));
const ThesisVaultView = lazy(() => import('./views/thesis/ThesisVaultView'));
const AgentsView = import.meta.env.MODE === 'test'
  ? lazy(() => import('./views/agents/AgentsView').then(module => ({ default: module.AgentsView })))
  : null;

type DesktopBridge = {
  postMessage: (message: string) => void;
  addEventListener: (type: 'message', listener: (event: MessageEvent) => void) => void;
  removeEventListener: (type: 'message', listener: (event: MessageEvent) => void) => void;
};

function readCollapsed(): boolean {
  try { return localStorage.getItem(SIDEBAR_COLLAPSED_KEY) === '1'; } catch { return false; }
}

export default function App() {
  return (
    <AppErrorBoundary>
      <TooltipProvider delayDuration={250}>
        <ToastProvider>
          <Shell />
        </ToastProvider>
      </TooltipProvider>
    </AppErrorBoundary>
  );
}

function Shell() {
  const { state, loading, error, retry } = useBootstrap();
  const { route, section, navigate } = useHashRoute();
  const status = useSocketStatus();
  const sessions = useSessions(state);
  const workspaces = useWorkspaces(state);
  const profiles = useProfiles(state);
  const { theme, toggle, uiStyle, motionTier, snapshot } = useAppearance(state?.settings ?? null);
  const showClouds = uiStyle === 'default' && motionTier === 'standard';
  const toast = useToast();
  const reduce = useReducedMotion();

  const desktop = getAxisDesktop();
  const [companion, setCompanion] = useState(() => !desktop && new URLSearchParams(window.location.search).get('windowMode') === 'sidebar');
  const [pinned, setPinned] = useState(true);
  useEffect(() => {
    if (!desktop?.getWindowMode) return;
    let changed = false;
    const unsubscribe = desktop.onWindowModeChange((mode, pin) => {
      changed = true;
      setCompanion(mode === 'sidebar');
      setPinned(pin);
    });
    void Promise.all([desktop.getWindowMode(), desktop.getAlwaysOnTop()]).then(([mode, pin]) => {
      if (!changed) { setCompanion(mode === 'sidebar'); setPinned(pin); }
    });
    return () => { changed = true; unsubscribe(); };
  }, [desktop]);
  const changeMode = (narrow: boolean) => {
    if (desktop) void desktop.setWindowMode(narrow ? 'sidebar' : 'workbench');
    else setCompanion(narrow);
  };
  const [selection, setSelection] = useState<WorkSelection | null>(null);
  const [workspaceChoice, setWorkspaceChoice] = useState<string | null>(null);
  const [threadSession, setThreadSession] = useState<Session | null>(null);
  const [created, setCreated] = useState<Session[]>([]);
  const [drawerOpen, setDrawerOpen] = useState(false);
  const [sidebarCollapsed, setSidebarCollapsed] = useState<boolean>(readCollapsed);
  const [reviewPref, setReviewPref] = useState<'auto' | 'open' | 'closed'>(
    import.meta.env.MODE === 'test' ? 'open' : 'auto',
  );
  const [hasReviewMaterial, setHasReviewMaterial] = useState(false);
  const [isCompactViewport, setIsCompactViewport] = useState(
    () => typeof window !== 'undefined' && window.innerWidth <= 1023,
  );
  const [paletteOpen, setPaletteOpen] = useState(false);
  const [instructionsOpen, setInstructionsOpen] = useState(false);
  const [greetingTick, setGreetingTick] = useState(0);
  const [drafts] = useState(createComposerDrafts);
  const [cloudPulse, setCloudPulse] = useState<{ seq: number; x: number; y: number } | null>(null);
  const shellRef = useRef<HTMLDivElement>(null);
  const contextWorkspaceId = threadSession?.workspaceId ?? workspaces.find(w => w.id === workspaceChoice)?.id
    ?? workspaces[0]?.id ?? null;
  const contextWorkspace = workspaces.find((w) => w.id === contextWorkspaceId) ?? null;
  const hasWorkSelection = route === 'work' && (selection !== null
    || import.meta.env.MODE !== 'test' && contextWorkspaceId !== null);
  const reviewOpen = reviewPref === 'open'
    ? true
    : reviewPref === 'closed'
      ? false
      : hasReviewMaterial && !isCompactViewport;

  useEffect(() => {
    const onResize = () => setIsCompactViewport(window.innerWidth <= 1023);
    window.addEventListener('resize', onResize);
    return () => window.removeEventListener('resize', onResize);
  }, []);

  const toggleReview = useCallback(() => {
    setReviewPref((cur) => {
      const isOpen = cur === 'open' ? true : cur === 'closed' ? false : hasReviewMaterial && !isCompactViewport;
      return isOpen ? 'closed' : 'open';
    });
  }, [hasReviewMaterial, isCompactViewport]);
  const openReview = useCallback(() => setReviewPref('open'), []);
  const resetReviewAuto = useCallback(() => {
    if (import.meta.env.MODE !== 'test') {
      setReviewPref('auto');
      setHasReviewMaterial(false);
    }
  }, []);

  const triggerCloudPulse = (clientX: number, clientY: number) => {
    if (!showClouds) return;
    const el = shellRef.current;
    if (!el) return;
    const rect = el.getBoundingClientRect();
    if (rect.width <= 0 || rect.height <= 0) return;
    const nx = (clientX - rect.left) / rect.width;
    const ny = 1 - (clientY - rect.top) / rect.height;
    setCloudPulse((cur) => ({ seq: (cur?.seq ?? 0) + 1, x: nx, y: ny }));
  };

  const toggleSidebarCollapsed = useCallback(() => setSidebarCollapsed((cur) => !cur), []);

  useEffect(() => {
    const reveal = () => { delete document.documentElement.dataset.prismPending; };
    if (uiStyle === 'obsidian-prism') {
      void import('./themes/obsidian-prism/obsidian-prism.css').then(reveal, reveal);
    } else {
      reveal();
    }
  }, [uiStyle]);

  useEffect(() => {
    const webview = (window as Window & { chrome?: { webview?: DesktopBridge } })
      .chrome?.webview;
    const electron = getAxisDesktop();
    if ((!webview && !electron) || loading) return;
    const lockThesis = () => {
      try { sessionStorage.removeItem(THESIS_SESSION_KEY); } catch { /* Storage unavailable. */ }
      window.dispatchEvent(new Event(THESIS_LOCK_EVENT));
    };
    const handleHost = (event: MessageEvent) => {
      if (event.data !== THESIS_LOCK_EVENT) return;
      lockThesis();
    };
    webview?.addEventListener('message', handleHost);
    const unlistenElectron = electron?.onLockThesis(lockThesis);
    webview?.postMessage(`axis-theme:${snapshot.resolvedTheme}:${snapshot.themeMode}:${snapshot.uiStyle}`);
    let frame = requestAnimationFrame(function waitForPaint() {
      if (document.documentElement.dataset.prismPending !== undefined) {
        frame = requestAnimationFrame(waitForPaint);
      } else {
        frame = requestAnimationFrame(() => {
          if (electron) {
            const style = getComputedStyle(document.documentElement);
            electron.notifyFrameReady({
              bg: style.getPropertyValue('--bg-base').trim() || undefined,
              fg: style.getPropertyValue('--text-primary').trim() || undefined,
            });
          }
          webview?.postMessage('axis-frame-ready');
        });
      }
    });
    return () => {
      cancelAnimationFrame(frame);
      webview?.removeEventListener('message', handleHost);
      unlistenElectron?.();
    };
  }, [loading, snapshot]);

  useEffect(() => {
    try { localStorage.setItem(SIDEBAR_COLLAPSED_KEY, sidebarCollapsed ? '1' : '0'); } catch { /* storage unavailable */ }
  }, [sidebarCollapsed]);

  useEffect(() => {
    socket.connect();
    return () => socket.close();
  }, []);

  useEffect(() => {
    const onKey = (e: KeyboardEvent) => {
      if (companion || e.defaultPrevented || e.isComposing) return;
      if (e.key === 'Escape') {
        if (e.repeat) return;
        if (paletteOpen) setPaletteOpen(false);
        else if (drawerOpen) setDrawerOpen(false);
        else if (hasWorkSelection && window.innerWidth <= 1023) setReviewPref('closed');
        return;
      }
      if (!(e.metaKey || e.ctrlKey) || e.shiftKey || e.altKey) return;

      const key = e.key.toLowerCase();
      if (key === 'k' || key === 'b' || (key === '\\' && hasWorkSelection)) {
        e.preventDefault();
        if (e.repeat) return;
        if (key === 'k') setPaletteOpen((v) => !v);
        else if (key === 'b') {
          if (window.innerWidth <= 900) setDrawerOpen((v) => !v);
          else toggleSidebarCollapsed();
        }
        else toggleReview();
      }
    };
    window.addEventListener('keydown', onKey);
    return () => window.removeEventListener('keydown', onKey);
  }, [companion, drawerOpen, hasWorkSelection, paletteOpen, toggleReview, toggleSidebarCollapsed]);

  // Server-side warnings/errors surface as toasts.
  useSocketEvent((e) => {
    if (e.type === 'log' && e.level !== 'info') {
      toast.push(e.level === 'error' ? 'error' : 'warn', e.message);
    }
  });

  const allSessions = useMemo(() => {
    const map = new Map<string, Session>();
    for (const s of created) map.set(s.id, s);
    for (const s of sessions) map.set(s.id, s);
    return [...map.values()].sort((a, b) => (a.updatedAt < b.updatedAt ? 1 : -1));
  }, [sessions, created]);

  const handleSessionCreated = (s: Session) => {
    setCreated((cur) => [...cur.filter((x) => x.id !== s.id), s]);
    setSelection({ kind: 'session', id: s.id });
    resetReviewAuto();
  };

  const handleWorkSelect = useCallback((sel: WorkSelection | null) => {
    setSelection(sel);
    resetReviewAuto();
  }, [resetReviewAuto]);

  const handleSelect = (sel: WorkSelection) => {
    handleWorkSelect(sel);
    setDrawerOpen(false);
    navigate('work');
  };

  const handleNewTask = () => {
    if (route === 'work' && selection === null) {
      setGreetingTick((n) => n + 1);
    }
    handleWorkSelect(null);
    setDrawerOpen(false);
    navigate('work');
  };

  const changeWorkspace = (id: string) => {
    setWorkspaceChoice(id);
    if (threadSession?.workspaceId !== id && selection) {
      setThreadSession(null);
      handleWorkSelect(null);
    }
  };

  if (loading) {
    return (
      <div className="boot-screen" role="status">
        <BrandMark theme={theme} size="lg" srLabel={false} />
        <LoaderCircle size={20} className="spin" aria-hidden />
        <span>正在加载 Axis-Evo…</span>
      </div>
    );
  }

  if (error || !state) {
    return (
      <div className="boot-screen">
        <BrandMark theme={theme} size="lg" srLabel={false} />
        <div className="error-card boot-error">无法加载应用状态：{error ?? '未知错误'}</div>
        <button className="button primary" onClick={retry}>
          重试
        </button>
      </div>
    );
  }

  return <>
    {companion && <Suspense fallback={<div className="boot-screen">正在打开侧边栏…</div>}>
      <Companion workspaces={workspaces} selected={contextWorkspaceId} theme={theme}
        onWorkspace={changeWorkspace} profileId={state.settings.defaultProfileId}
        pinned={pinned} onPin={desktop ? () => void desktop.setAlwaysOnTop(!pinned) : undefined}
        onFull={(session) => {
          if (session) { handleSessionCreated(session); navigate('work'); }
          changeMode(false);
        }} />
    </Suspense>}
    <Activity mode={companion ? 'hidden' : 'visible'}>
    <div className="shell" ref={shellRef}>
      {showClouds && (
        <Suspense fallback={null}>
          <HalftoneCloudCanvas
            theme={theme}
            intensity={route === 'work' && selection === null ? 'hero' : 'ambient'}
            pulse={cloudPulse}
          />
        </Suspense>
      )}
      <AnimatePresence>
        {drawerOpen && <motion.div className="sidebar-scrim" onClick={() => setDrawerOpen(false)} aria-hidden
          {...motionProps(reduce, fadeIn, transitionFast)} />}
      </AnimatePresence>
      <Sidebar
        sessions={allSessions}
        workspaces={workspaces}
        workspaceId={contextWorkspaceId}
        onWorkspaceChange={changeWorkspace}
        selection={selection}
        onSelect={handleSelect}
        onNewTask={handleNewTask}
        onOpenInstructions={() => { setDrawerOpen(false); setInstructionsOpen(true); }}
        route={route}
        navigate={(next) => { setDrawerOpen(false); navigate(next); }}
        theme={theme}
        onToggleTheme={toggle}
        onToggleCollapsed={drawerOpen ? () => setDrawerOpen(false) : toggleSidebarCollapsed}
        open={drawerOpen}
        collapsed={sidebarCollapsed && !drawerOpen}
      />
      {instructionsOpen && <Suspense fallback={null}>
        <InstructionsEditor workspaceId={contextWorkspaceId ?? undefined} workspaceName={contextWorkspace?.name}
          onClose={() => setInstructionsOpen(false)} />
      </Suspense>}
      <div className="main">
        <ConnectionBanner status={status} />
        <TopBar
          route={route}
          workspaceName={contextWorkspace?.name ?? null}
          mode={threadSession?.mode ?? state.settings.defaultMode}
          reviewOpen={reviewOpen}
          reviewAvailable={hasWorkSelection}
          onToggleReview={toggleReview}
          onCompanion={() => changeMode(true)}
          onNewTask={handleNewTask}
          onOpenPalette={() => setPaletteOpen(true)}
          onOpenDrawer={() => setDrawerOpen(true)}
        />
        <main className="view">
          <motion.div
            key={route}
            className="view-frame"
            {...motionProps(reduce, fadeIn, transitionFast)}
          >
            {route === 'work' && (
              <WorkView
                workspaces={workspaces}
                activeWorkspaceId={contextWorkspaceId}
                onWorkspaceChange={changeWorkspace}
                profiles={profiles}
                settings={state.settings}
                sessions={allSessions}
                selection={selection}
                onSelect={handleWorkSelect}
                onSessionCreated={handleSessionCreated}
                navigate={navigate}
                reviewOpen={reviewOpen}
                onToggleReview={toggleReview}
                onOpenReview={openReview}
                onReviewMaterialChange={setHasReviewMaterial}
                theme={theme}
                greetingTick={greetingTick}
                onHeroPulse={triggerCloudPulse}
                onThreadChange={setThreadSession}
                onOpenModelSettings={() => navigate('settings', 'profiles')}
                drafts={drafts}
              />
            )}
            <Suspense fallback={<div className="empty-card" role="status">正在加载页面…</div>}>
              {route === 'skills' && <SkillsView key={`skills-${contextWorkspaceId}-${section ?? ''}`}
                workspaces={workspaces} preferredWorkspace={contextWorkspaceId} initialGraph={section === 'constellation'}
                onWorkspaceChange={changeWorkspace} />}
              {route === 'memory' && <MemoryView key={`memory-${contextWorkspaceId}-${section ?? ''}`}
                workspaces={workspaces} sessions={allSessions} currentSession={threadSession}
                preferredWorkspace={contextWorkspaceId} initialGraph={section === 'constellation'} onWorkspaceChange={changeWorkspace} />}
              {route === 'agents' && AgentsView && <AgentsView />}
              {route === 'thesis' && <ThesisVaultView />}
              {route === 'settings' && (
                <SettingsView profiles={profiles} section={section} onNavigateSection={(id) => navigate('settings', id)} />
              )}
            </Suspense>
          </motion.div>
        </main>
        <StatusBar workspaceId={contextWorkspaceId} session={threadSession} status={status} />
      </div>
      {paletteOpen && (
        <Suspense fallback={null}>
          <CommandPalette
            open={paletteOpen}
            onOpenChange={setPaletteOpen}
            sessions={allSessions}
            onNavigate={navigate}
            onSelectSession={(id) => handleSelect({ kind: 'session', id })}
            onNewTask={handleNewTask}
          />
        </Suspense>
      )}
    </div>
    </Activity>
  </>;
}
