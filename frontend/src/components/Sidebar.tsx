import { BookOpenCheck, LayoutDashboard, LogOut, MessageSquare, Plus, Trash2, X } from 'lucide-react';
import { ConversationSummary, User } from '../api';

type Props = {
  college: string; user: User; conversations: ConversationSummary[]; activeId: string | null; view: 'chat' | 'admin';
  onNew: () => void; onOpen: (id: string) => void; onDelete: (id: string) => void; onAdmin: () => void; onSignOut: () => void; onClose: () => void;
};

function bucket(iso: string): string {
  const days = (Date.now() - new Date(iso).getTime()) / 86400000;
  return days < 1 ? 'Today' : days < 2 ? 'Yesterday' : days < 7 ? 'Previous 7 days' : 'Older';
}

export default function Sidebar(p: Props) {
  const groups: [string, ConversationSummary[]][] = [];
  for (const c of p.conversations) {
    const b = bucket(c.updated_at);
    const g = groups.find(([k]) => k === b);
    g ? g[1].push(c) : groups.push([b, [c]]);
  }
  return (
    <aside className="flex h-full w-72 shrink-0 flex-col border-r border-slate-200 bg-white dark:border-slate-800 dark:bg-slate-900">
      <div className="flex h-16 items-center gap-3 px-4">
        <span className="grid h-9 w-9 place-items-center rounded-xl bg-brand-800"><BookOpenCheck size={18} className="text-accent-400" /></span>
        <span className="flex-1 font-display font-bold">{p.college} AI Assistant</span>
        <button onClick={p.onClose} className="rounded-lg p-1.5 text-slate-500 hover:bg-slate-100 lg:hidden dark:hover:bg-slate-800" aria-label="Close sidebar"><X size={18} /></button>
      </div>
      <div className="space-y-1 px-3">
        <button onClick={p.onNew} className="flex w-full items-center gap-2 rounded-lg bg-brand-700 px-3 py-2.5 text-sm font-semibold text-white shadow-sm hover:bg-brand-800">
          <Plus size={16} /> New chat
        </button>
        {p.user.is_admin && (
          <button onClick={p.onAdmin} className={`flex w-full items-center gap-2 rounded-lg px-3 py-2 text-sm font-medium ${p.view === 'admin' ? 'bg-brand-50 text-brand-700 dark:bg-brand-900 dark:text-brand-100' : 'text-slate-600 hover:bg-slate-100 dark:text-slate-300 dark:hover:bg-slate-800'}`}>
            <LayoutDashboard size={16} /> Admin dashboard
          </button>
        )}
      </div>
      <nav className="scrollbar-thin mt-4 flex-1 overflow-y-auto px-3 pb-3" aria-label="Conversations">
        {p.conversations.length === 0 && <p className="px-3 py-2 text-sm text-slate-400">Your conversations will appear here.</p>}
        {groups.map(([label, items]) => (
          <div key={label} className="mb-3">
            <p className="px-3 pb-1 text-[11px] font-semibold uppercase tracking-wider text-slate-400">{label}</p>
            {items.map((c) => {
              const active = p.view === 'chat' && c.id === p.activeId;
              return (
                <div key={c.id} className={`group flex items-center rounded-lg ${active ? 'bg-brand-50 dark:bg-brand-900' : 'hover:bg-slate-100 dark:hover:bg-slate-800'}`}>
                  <button onClick={() => p.onOpen(c.id)} title={c.title}
                    className={`flex min-w-0 flex-1 items-center gap-2 px-3 py-2 text-left text-sm ${active ? 'font-semibold text-brand-700 dark:text-brand-100' : 'text-slate-600 dark:text-slate-300'}`}>
                    <MessageSquare size={14} className="shrink-0 opacity-60" /><span className="truncate">{c.title}</span>
                  </button>
                  <button onClick={() => p.onDelete(c.id)} aria-label={`Delete ${c.title}`}
                    className="mr-1 rounded-md p-1.5 text-slate-400 opacity-0 hover:bg-red-50 hover:text-red-600 focus:opacity-100 group-hover:opacity-100 max-lg:opacity-100 dark:hover:bg-red-950">
                    <Trash2 size={14} />
                  </button>
                </div>
              );
            })}
          </div>
        ))}
      </nav>
      <div className="flex items-center gap-3 border-t border-slate-200 p-3 dark:border-slate-800">
        <span className="grid h-9 w-9 place-items-center rounded-full bg-brand-100 font-semibold text-brand-700 dark:bg-brand-800 dark:text-brand-100">{p.user.username[0]?.toUpperCase()}</span>
        <div className="min-w-0 flex-1">
          <p className="truncate text-sm font-semibold">{p.user.username}</p>
          <p className="text-xs text-slate-400">{p.user.is_admin ? 'Administrator' : 'Student'}</p>
        </div>
        <button onClick={p.onSignOut} className="rounded-lg p-2 text-slate-500 hover:bg-slate-100 dark:hover:bg-slate-800" title="Sign out" aria-label="Sign out"><LogOut size={16} /></button>
      </div>
    </aside>
  );
}
