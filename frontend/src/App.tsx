import { useCallback, useEffect, useRef, useState } from 'react';
import { Menu, Moon, Sun } from 'lucide-react';
import { api, ApiError, ConversationSummary, Me, Message, User } from './api';
import AuthScreen from './components/AuthScreen';
import Sidebar from './components/Sidebar';
import Chat from './components/Chat';
import AdminDashboard from './components/admin/AdminDashboard';

function useTheme() {
  const [dark, setDark] = useState(() => {
    try {
      const saved = localStorage.getItem('theme');
      if (saved) return saved === 'dark';
    } catch { /* storage unavailable */ }
    return window.matchMedia?.('(prefers-color-scheme: dark)').matches ?? false;
  });
  useEffect(() => {
    document.documentElement.classList.toggle('dark', dark);
    try { localStorage.setItem('theme', dark ? 'dark' : 'light'); } catch { /* ignore */ }
  }, [dark]);
  return [dark, setDark] as const;
}

export default function App() {
  const [me, setMe] = useState<Me | null>(null);
  const [bootError, setBootError] = useState('');
  const [view, setView] = useState<'chat' | 'admin'>(() => (location.hash === '#admin' ? 'admin' : 'chat'));
  const [conversations, setConversations] = useState<ConversationSummary[]>([]);
  const [activeId, setActiveId] = useState<string | null>(null);
  const [messages, setMessages] = useState<Message[]>([]);
  const [busy, setBusy] = useState(false);
  const [loadingConv, setLoadingConv] = useState(false);
  const [suggestions, setSuggestions] = useState<string[]>([]);
  const [sidebarOpen, setSidebarOpen] = useState(() => window.innerWidth >= 1024);
  const [dark, setDark] = useTheme();
  const inflight = useRef<AbortController | null>(null);

  const user = me?.user ?? null;
  const college = me?.college ?? 'PCCOE';

  const boot = useCallback(() => {
    setBootError('');
    api<Me>('/auth/me').then(setMe).catch((e) => setBootError((e as Error).message));
  }, []);
  useEffect(boot, [boot]);
  useEffect(() => { document.title = `${college} AI Assistant`; }, [college]);
  useEffect(() => { history.replaceState(null, '', view === 'admin' ? '#admin' : location.pathname); }, [view]);

  const signedOut = () => setMe((m) => (m ? { ...m, user: null } : m));
  const refresh = useCallback(async () => {
    try { setConversations(await api<ConversationSummary[]>('/conversations')); }
    catch (e) { if (e instanceof ApiError && e.status === 401) signedOut(); }
  }, []);
  useEffect(() => {
    if (!user) return;
    refresh();
    api<string[]>('/suggestions').then(setSuggestions).catch(() => setSuggestions([]));
  }, [user, refresh]);

  const closeOnMobile = () => { if (window.innerWidth < 1024) setSidebarOpen(false); };

  function newChat() {
    inflight.current?.abort();
    setView('chat'); setActiveId(null); setMessages([]); closeOnMobile();
  }

  async function open(id: string) {
    inflight.current?.abort();
    setView('chat'); setActiveId(id); setLoadingConv(true); closeOnMobile();
    try {
      const r = await api<{ messages: Message[] }>(`/conversations/${id}`);
      setMessages(r.messages);
    } catch (e) {
      setMessages([{ role: 'assistant', content: (e as Error).message, citations: [], failed: true }]);
    } finally { setLoadingConv(false); }
  }

  async function remove(id: string) {
    if (!confirm('Delete this conversation? This cannot be undone.')) return;
    try {
      await api(`/conversations/${id}`, { method: 'DELETE' });
      if (id === activeId) newChat();
      refresh();
    } catch (e) { alert((e as Error).message); }
  }

  async function send(text: string, replaceLast = false) {
    if (busy) return; // prevents duplicate submissions
    const controller = new AbortController();
    inflight.current = controller;
    setBusy(true);
    setMessages((m) => [...(replaceLast ? m.slice(0, -2) : m), { role: 'user', content: text, citations: [] },
      { role: 'assistant', content: '', citations: [], pending: true }]);
    try {
      const r = await api<{ conversation_id: string; answer: string; citations: any[]; meta: Record<string, any> }>(
        '/chat', { body: { message: text, conversation_id: activeId }, signal: controller.signal, timeoutMs: 90000 });
      setMessages((m) => [...m.slice(0, -1), { role: 'assistant', content: r.answer, citations: r.citations, meta: r.meta }]);
      if (r.conversation_id !== activeId) setActiveId(r.conversation_id);
      refresh();
    } catch (e) {
      if (e instanceof ApiError && e.status === 401) { signedOut(); return; }
      const cancelled = e instanceof ApiError && e.status === 499;
      setMessages((m) => [...m.slice(0, -1), { role: 'assistant', content: cancelled ? 'Stopped.' : (e as Error).message, citations: [], failed: true }]);
    } finally {
      setBusy(false);
      inflight.current = null;
    }
  }

  function retry() {
    const last = [...messages].reverse().find((m) => m.role === 'user');
    if (last) send(last.content, true);
  }

  async function signOut() {
    inflight.current?.abort();
    await api('/auth/logout', { body: {} }).catch(() => undefined);
    signedOut(); setConversations([]); setMessages([]); setActiveId(null); setView('chat');
  }

  if (bootError) {
    return (
      <div className="grid h-full place-content-center gap-4 p-6 text-center">
        <p className="text-slate-600">{bootError}</p>
        <button onClick={boot} className="mx-auto rounded-lg bg-brand-700 px-4 py-2 font-semibold text-white">Retry</button>
      </div>
    );
  }
  if (!me) return <div className="grid h-full place-content-center text-slate-400">Loading…</div>;
  if (!user) {
    return <AuthScreen college={college} collegeFull={me.college_full_name} registrationOpen={me.registration_open}
      onSignedIn={(u: User) => { setMe({ ...me, user: u }); newChat(); }} />;
  }

  const title = view === 'admin' ? 'Admin dashboard' : conversations.find((c) => c.id === activeId)?.title || 'New chat';
  return (
    <div className="flex h-full overflow-hidden">
      {sidebarOpen && (
        <>
          <div className="fixed inset-0 z-30 bg-slate-900/40 lg:hidden" onClick={() => setSidebarOpen(false)} />
          <div className="fixed inset-y-0 left-0 z-40 lg:static">
            <Sidebar college={college} user={user} conversations={conversations} activeId={activeId} view={view}
              onNew={newChat} onOpen={open} onDelete={remove} onAdmin={() => { setView('admin'); closeOnMobile(); }}
              onSignOut={signOut} onClose={() => setSidebarOpen(false)} />
          </div>
        </>
      )}
      <main className="flex min-w-0 flex-1 flex-col">
        <header className="flex h-16 shrink-0 items-center gap-3 border-b border-slate-200 px-4 dark:border-slate-800">
          <button onClick={() => setSidebarOpen(!sidebarOpen)} className="rounded-lg p-2 text-slate-500 hover:bg-slate-100 dark:hover:bg-slate-800" aria-label="Toggle sidebar"><Menu size={18} /></button>
          <h1 className="min-w-0 flex-1 truncate font-semibold">{title}</h1>
          <button onClick={() => setDark(!dark)} className="rounded-lg p-2 text-slate-500 hover:bg-slate-100 dark:hover:bg-slate-800" aria-label="Toggle dark mode">
            {dark ? <Sun size={18} /> : <Moon size={18} />}
          </button>
        </header>
        {view === 'admin' && user.is_admin
          ? <AdminDashboard />
          : <Chat college={college} username={user.username} messages={messages} busy={busy} loading={loadingConv} suggestions={suggestions}
              onSend={(t) => send(t)} onCancel={() => inflight.current?.abort()} onRetry={retry} />}
      </main>
    </div>
  );
}
