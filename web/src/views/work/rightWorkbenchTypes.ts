import type { Profile, Session, Task, Workspace } from '@axis/protocol';
import type { ConversationHook } from '../../hooks/useConversation';
import type { Route } from '../../hooks/useHashRoute';
import type { FileSelection } from '../../lib/filePreview';

export type PanelKind = 'start' | 'chat' | 'receipts' | 'graph' | 'files' | 'artifact';
export type PanelTarget = { kind: PanelKind; label: string; value?: string };
export type CanvasTab = PanelTarget & { id: number };
export interface RightContext {
  workspace: Workspace;
  workspaces: Workspace[];
  task: Task | null;
  session: Session | null;
  conversation: ConversationHook;
  profile: Profile | undefined;
  sideSession: Session | undefined;
  onSideSession: (session: Session) => void;
  navigate: (route: Route, section?: string) => void;
  onOpenSession: (session: Session) => void;
}

export type RightWorkbenchProps = RightContext & {
  requestFile?: FileSelection;
  requestEvidence?: number;
  onClose: () => void;
  full: boolean;
  onFull: () => void;
};
