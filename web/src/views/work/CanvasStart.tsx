import { useEffect, useState } from 'react';
import { FileSearch, Folder, GitFork, MessageSquare, Search, Terminal } from 'lucide-react';
import type { Skill } from '@axis/protocol';
import { useSocket } from '../../hooks/useSocket';
import type { MemoryList } from '../memory/types';
import type { PanelTarget } from './rightWorkbenchTypes';

const shortcuts = [
  { kind: 'chat', label: '侧边聊天', icon: MessageSquare },
  { kind: 'receipts', label: '终端与回执', icon: Terminal },
  { kind: 'graph', label: 'Skill 进化图谱', icon: GitFork },
  { kind: 'files', label: '文件与文档', icon: Folder },
] as const;

export function CanvasStart({ workspaceId, onOpen }: { workspaceId: string; onOpen: (target: PanelTarget) => void }) {
  const { request } = useSocket();
  const [query, setQuery] = useState('');
  const [files, setFiles] = useState<string[]>([]);
  const [failure, setFailure] = useState('');
  const [memory, setMemory] = useState<MemoryList['items']>([]);
  const [skills, setSkills] = useState<Skill[]>([]);
  const [searching, setSearching] = useState(false);
  const term = query.trim().toLocaleLowerCase();
  useEffect(() => {
    let active = true;
    Promise.all([
      request<MemoryList>('memory.list', { workspaceId, scope: 'workspace', status: 'confirmed' }),
      request<{ skills: Skill[] }>('skill.list', { workspaceId }),
    ]).then(([memories, result]) => {
      if (active) { setMemory(memories.items); setSkills(result.skills); }
    }, () => { if (active) setFailure('记忆或 Skill 索引暂不可用。'); });
    return () => { active = false; };
  }, [request, workspaceId]);
  useEffect(() => {
    setFiles([]);
    if (!term) { setSearching(false); return; }
    setSearching(true);
    let active = true;
    const timer = setTimeout(() => {
      void request<{ paths: string[] }>('fs.search', { workspaceId, q: term }).then(
        value => { if (active) setFiles(value.paths); },
        () => { if (active) setFailure('工作区文件查询失败。'); },
      ).finally(() => { if (active) setSearching(false); });
    }, 230);
    return () => { active = false; clearTimeout(timer); };
  }, [request, workspaceId, term]);

  const memories = term ? memory.filter(item => item.title.toLocaleLowerCase().includes(term)
    || item.summary.toLocaleLowerCase().includes(term)).slice(0, 8) : [];
  const matches = term ? skills.filter(item => item.name.toLocaleLowerCase().includes(term)).slice(0, 8) : [];

  return <div className="right-canvas-start">
    <h2>工作画布</h2>
    <label className="right-search"><Search size={16} aria-hidden />
      <input type="search" value={query} maxLength={160} onChange={event => setQuery(event.target.value)}
        placeholder="搜索文件、记忆或 Skill" aria-label="搜索文件、记忆或 Skill" />
    </label>
    {!term ? <div className="right-shortcuts">
      {shortcuts.map(({ icon: Icon, kind, label }) => <button type="button" key={kind} onClick={() => onOpen({ kind, label })}>
        <Icon size={20} aria-hidden /><span>{label}</span></button>)}
    </div> : <ul className="right-search-results">
      {files.map(path => <li key={path}><button className="text-button" onClick={() => onOpen({
        kind: 'files', value: path, label: path.split('/').at(-1) ?? path,
      })}><FileSearch size={15} aria-hidden /> {path}</button></li>)}
      {memories.map(item => <li key={item.id}><button className="text-button" onClick={() => onOpen({
        kind: 'graph', label: item.title, value: item.id,
      })}>记忆 / {item.title}</button></li>)}
      {matches.map(item => <li key={item.id}><button className="text-button" onClick={() => onOpen({
        kind: 'graph', label: item.name, value: item.id,
      })}>Skill / {item.name}</button></li>)}
      {!searching && !files.length && !memories.length && !matches.length && <li>未找到匹配项</li>}
      {searching && <li role="status">正在查询文件…</li>}
    </ul>}
    {failure && <p className="right-loading" role="status">{failure}</p>}
  </div>;
}
