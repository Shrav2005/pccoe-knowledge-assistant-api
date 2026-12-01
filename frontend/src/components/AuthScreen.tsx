import { useState } from 'react';
import { BookOpenCheck, Loader2, ShieldCheck } from 'lucide-react';
import { api, User } from '../api';

type Props = { college: string; collegeFull: string; registrationOpen: boolean; onSignedIn: (u: User) => void };

export default function AuthScreen({ college, collegeFull, registrationOpen, onSignedIn }: Props) {
  const [mode, setMode] = useState<'login' | 'register'>('login');
  const [username, setUsername] = useState('');
  const [password, setPassword] = useState('');
  const [error, setError] = useState('');
  const [busy, setBusy] = useState(false);

  async function submit(e: React.FormEvent) {
    e.preventDefault();
    if (busy) return;
    setError('');
    setBusy(true);
    try {
      const r = await api<{ user: User }>(mode === 'login' ? '/auth/login' : '/auth/register', { body: { username: username.trim(), password } });
      onSignedIn(r.user);
    } catch (err) {
      setError((err as Error).message);
    } finally {
      setBusy(false);
    }
  }

  const input = 'mt-1.5 block w-full rounded-lg border border-slate-300 bg-white px-3 py-2.5 text-[15px] shadow-sm outline-none transition focus:border-brand-500 focus:ring-2 focus:ring-brand-100 dark:border-slate-700 dark:bg-slate-900 dark:focus:ring-brand-800';
  return (
    <main className="grid min-h-full lg:grid-cols-[1.1fr_1fr]">
      <section className="relative hidden overflow-hidden bg-brand-800 p-12 text-white lg:flex lg:flex-col lg:justify-between">
        <div className="absolute -right-24 -top-24 h-96 w-96 rounded-full bg-brand-600/40 blur-3xl" />
        <div className="absolute -bottom-32 -left-16 h-96 w-96 rounded-full bg-accent-500/20 blur-3xl" />
        <div className="relative flex items-center gap-3 font-display text-lg font-bold">
          <span className="grid h-10 w-10 place-items-center rounded-xl bg-white/10 ring-1 ring-white/20"><BookOpenCheck className="text-accent-400" /></span>
          {college} AI Assistant
        </div>
        <div className="relative max-w-lg">
          <h1 className="font-display text-4xl font-extrabold leading-tight">Answers about {college}, straight from official sources.</h1>
          <p className="mt-4 text-lg text-brand-100">Admissions, fees, departments, HODs, syllabus, exams, timetables, scholarships, placements and more —
            every answer links to the exact page or PDF page it came from.</p>
          <ul className="mt-8 space-y-3 text-brand-100">
            {['Reads web pages, PDFs, Word, Excel and PowerPoint files', 'Cites the official URL and page number', 'Says so when it cannot verify something'].map((t) => (
              <li key={t} className="flex items-center gap-3"><ShieldCheck size={18} className="text-accent-400" />{t}</li>
            ))}
          </ul>
        </div>
        <p className="relative text-sm text-brand-200">An independent student information aid for {collegeFull}. Not an official college service.</p>
      </section>
      <section className="flex items-center justify-center p-6">
        <form onSubmit={submit} className="w-full max-w-sm">
          <div className="mb-8 flex items-center gap-3 font-display text-lg font-bold lg:hidden">
            <span className="grid h-10 w-10 place-items-center rounded-xl bg-brand-800"><BookOpenCheck className="text-accent-400" /></span>
            {college} AI Assistant
          </div>
          <h2 className="font-display text-2xl font-bold">{mode === 'login' ? 'Welcome back' : 'Create your account'}</h2>
          <p className="mt-1 text-sm text-slate-500">{mode === 'login' ? 'Sign in to continue your conversations.' : 'Your chat history stays private to your account.'}</p>
          {registrationOpen && (
            <div className="mt-6 grid grid-cols-2 rounded-lg bg-slate-200/70 p-1 text-sm font-semibold dark:bg-slate-800" role="tablist">
              {(['login', 'register'] as const).map((m) => (
                <button key={m} type="button" role="tab" aria-selected={mode === m} onClick={() => { setMode(m); setError(''); }}
                  className={`rounded-md py-2 transition ${mode === m ? 'bg-white shadow-sm dark:bg-slate-700' : 'text-slate-500 hover:text-slate-700 dark:hover:text-slate-300'}`}>
                  {m === 'login' ? 'Sign in' : 'Register'}
                </button>
              ))}
            </div>
          )}
          <label className="mt-6 block text-sm font-medium">Username
            <input className={input} required minLength={3} maxLength={64} autoComplete="username" value={username} onChange={(e) => setUsername(e.target.value)} />
          </label>
          <label className="mt-4 block text-sm font-medium">Password
            <input className={input} required minLength={mode === 'register' ? 8 : 1} type="password" value={password}
              autoComplete={mode === 'login' ? 'current-password' : 'new-password'} onChange={(e) => setPassword(e.target.value)}
              placeholder={mode === 'register' ? 'At least 8 characters' : ''} />
          </label>
          {error && <div role="alert" className="mt-4 rounded-lg bg-red-50 px-3 py-2.5 text-sm text-red-700 dark:bg-red-950/50 dark:text-red-300">{error}</div>}
          <button disabled={busy} className="mt-6 flex w-full items-center justify-center gap-2 rounded-lg bg-brand-700 py-2.5 font-semibold text-white shadow-sm transition hover:bg-brand-800 disabled:opacity-60">
            {busy && <Loader2 size={16} className="animate-spin" />}{mode === 'login' ? 'Sign in' : 'Create account'}
          </button>
        </form>
      </section>
    </main>
  );
}
