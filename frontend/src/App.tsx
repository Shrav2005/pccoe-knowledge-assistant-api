import { useCallback, useEffect, useState } from 'react';
import { Menu } from 'lucide-react';
import { api, ApiError, Citation, ConversationSummary, Message, User } from './api';
import AuthScreen from './components/AuthScreen';
import Sidebar from './components/Sidebar';
import Chat from './components/Chat';
import SourcesView from './components/SourcesView';

type Me = { user: User | null; registration_open: boolean; college: string };

export default function App() {
  const [me, setMe] = useState<Me | null>(null);
  const [bootError, setBootError] = useState('');
  const [view, setView] = useState<'chat' | 'sources'>('chat');
  const [conversations, setConversations] = useState<ConversationSummary[]>([]);
  const [activeId, setActiveId] = useState<string | null>(null);
  const [messages, setMessages] = useState<Message[]>([]);
  const [busy, setBusy] = useState(false);
  const [loadingConv, setLoadingConv] = useState(false);
  const [sidebarOpen, setSidebarOpen] = useState(() => window.innerWidth > 820);

  const college = me?.college ?? 'PCCOE';
  const user = me?.user ?? null;

  const boot = useCallback(() => {
    setBootError('');
    api<Me>('/auth/me').then(setMe).catch((e) => setBootError((e as Error).message));
  }, []);
  useEffect(boot, [boot]);

  const refreshConversations = useCallback(async () => {
    try { setConversations(await api<ConversationSummary[]>('/conversations')); }
    catch (e) { if (e instanceof ApiError && e.status === 401) setMe((m) => (m ? { ...m, user: null } : m)); }
  }, []);
  useEffect(() => { if (user) refreshConversations(); }, [user, refreshConversations]);
  useEffect(() => { document.title = `${college} Knowledge Assistant`; }, [college]);

  const closeOnMobile = () => { if (window.innerWidth <= 820) setSidebarOpen(false); };

  function newChat() {
    setView('chat');
    setActiveId(null);
    setMessages([]);
    closeOnMobile();
  }

  async function openConversation(id: string) {
    setView('chat');
    setActiveId(id);
    setLoadingConv(true);
    closeOnMobile();
    try {
      const r = await api<{ messages: Message[] }>(`/conversations/${id}`);
      setMessages(r.messages);
    } catch (e) {
      setMessages([{ role: 'assistant', content: (e as Error).message, citations: [], failed: true }]);
    } finally {
      setLoadingConv(false);
    }
  }

  async function deleteConversation(id: string) {
    if (!window.confirm('Delete this conversation? This cannot be undone.')) return;
    try {
      await api(`/conversations/${id}`, { method: 'DELETE' });
      if (id === activeId) newChat();
      refreshConversations();
    } catch (e) {
      window.alert((e as Error).message);
    }
  }

  async function send(text: string, replaceLast = false) {
    if (busy) return;
    setBusy(true);
    setMessages((m) => {
      const base = replaceLast ? m.slice(0, -2) : m;
      return [...base, { role: 'user', content: text, citations: [] }, { role: 'assistant', content: '', citations: [], pending: true }];
    });
    try {
      const r = await api<{ conversation_id: string; answer: string; citations: Citation[]; meta: Record<string, unknown> }>(
        '/chat', { body: { message: text, conversation_id: activeId } });
      setMessages((m) => [...m.slice(0, -1), { role: 'assistant', content: r.answer, citations: r.citations, meta: r.meta }]);
      if (r.conversation_id !== activeId) setActiveId(r.conversation_id);
      refreshConversations();
    } catch (e) {
      if (e instanceof ApiError && e.status === 401) { setMe((m) => (m ? { ...m, user: null } : m)); return; }
      setMessages((m) => [...m.slice(0, -1), { role: 'assistant', content: (e as Error).message, citations: [], failed: true }]);
    } finally {
      setBusy(false);
    }
  }

  function retry() {
    const lastUser = [...messages].reverse().find((m) => m.role === 'user');
    if (lastUser) send(lastUser.content, true);
  }

  async function signOut() {
    await api('/auth/logout', { body: {} }).catch(() => undefined);
    setMe((m) => (m ? { ...m, user: null } : m));
    setConversations([]);
    setMessages([]);
    setActiveId(null);
  }

  if (bootError) {
    return <div className="boot"><p>{bootError}</p><button className="primary" onClick={boot}>Retry</button></div>;
  }
  if (!me) return <div className="boot"><p>Starting {college} Knowledge Assistant…</p></div>;
  if (!user) {
    return <AuthScreen college={college} registrationOpen={me.registration_open} onSignedIn={(u) => { setMe({ ...me, user: u }); newChat(); }} />;
  }

  const activeTitle = conversations.find((c) => c.id === activeId)?.title;
  return (
    <div className={`layout ${sidebarOpen ? 'with-sidebar' : ''}`}>
      {sidebarOpen && (
        <>
          <div className="scrim" onClick={() => setSidebarOpen(false)} />
          <Sidebar college={college} user={user} conversations={conversations} activeId={activeId} view={view}
            onNewChat={newChat} onOpen={openConversation} onDelete={deleteConversation}
            onSources={() => { setView('sources'); closeOnMobile(); }} onSignOut={signOut} onClose={() => setSidebarOpen(false)} />
        </>
      )}
      <main className="main">
        <header>
          <button className="icon" onClick={() => setSidebarOpen(!sidebarOpen)} aria-label="Toggle sidebar"><Menu size={18} /></button>
          <b className="header-title">{view === 'sources' ? 'Sources & coverage' : activeTitle || 'New chat'}</b>
          <span className="private">● Private to {user.username}</span>
        </header>
        {view === 'chat'
          ? <Chat college={college} username={user.username} messages={messages} busy={busy} loading={loadingConv} onSend={(t) => send(t)} onRetry={retry} />
          : <SourcesView user={user} />}
      </main>
    </div>
  );
}
