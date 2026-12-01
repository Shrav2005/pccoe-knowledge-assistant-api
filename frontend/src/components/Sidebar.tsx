import { BookOpen, Database, LogOut, MessageSquarePlus, Trash2, X } from 'lucide-react';
import { ConversationSummary, User } from '../api';

type Props = {
  college: string;
  user: User;
  conversations: ConversationSummary[];
  activeId: string | null;
  view: 'chat' | 'sources';
  onNewChat: () => void;
  onOpen: (id: string) => void;
  onDelete: (id: string) => void;
  onSources: () => void;
  onSignOut: () => void;
  onClose: () => void;
};

function groupLabel(iso: string): string {
  const d = new Date(iso.replace(' ', 'T') + 'Z');
  const days = (Date.now() - d.getTime()) / 86400000;
  if (days < 1) return 'Today';
  if (days < 2) return 'Yesterday';
  if (days < 7) return 'Previous 7 days';
  return 'Older';
}

export default function Sidebar(p: Props) {
  const groups: [string, ConversationSummary[]][] = [];
  for (const c of p.conversations) {
    const label = groupLabel(c.updated_at);
    const g = groups.find(([l]) => l === label);
    if (g) g[1].push(c);
    else groups.push([label, [c]]);
  }
  return (
    <aside className="sidebar">
      <div className="sidebrand">
        <span className="mini-logo"><BookOpen size={17} /></span>
        <span>{p.college} Assistant</span>
        <button className="icon close-sidebar" onClick={p.onClose} aria-label="Close sidebar"><X size={18} /></button>
      </div>
      <button className="new-chat" onClick={p.onNewChat}><MessageSquarePlus size={16} />New chat</button>
      <button className={`nav ${p.view === 'sources' ? 'selected' : ''}`} onClick={p.onSources}><Database size={16} />Sources &amp; coverage</button>
      <div className="history">
        {p.conversations.length === 0 && <div className="history-empty">Your conversations will appear here.</div>}
        {groups.map(([label, items]) => (
          <div key={label}>
            <small className="label">{label}</small>
            {items.map((c) => (
              <div key={c.id} className={`conv ${p.view === 'chat' && c.id === p.activeId ? 'selected' : ''}`}>
                <button className="conv-title" onClick={() => p.onOpen(c.id)} title={c.title}>{c.title}</button>
                <button className="icon conv-delete" onClick={() => p.onDelete(c.id)} aria-label={`Delete ${c.title}`}><Trash2 size={14} /></button>
              </div>
            ))}
          </div>
        ))}
      </div>
      <div className="account">
        <div className="avatar">{p.user.username[0]?.toUpperCase()}</div>
        <div className="who"><b>{p.user.username}</b>{p.user.is_admin && <small>Administrator</small>}</div>
        <button className="icon" onClick={p.onSignOut} title="Sign out" aria-label="Sign out"><LogOut size={16} /></button>
      </div>
    </aside>
  );
}
