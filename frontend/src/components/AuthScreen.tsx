import { useState } from 'react';
import { BookOpen, Loader2 } from 'lucide-react';
import { api, User } from '../api';

type Props = { college: string; registrationOpen: boolean; onSignedIn: (user: User) => void };

export default function AuthScreen({ college, registrationOpen, onSignedIn }: Props) {
  const [mode, setMode] = useState<'login' | 'register'>('login');
  const [username, setUsername] = useState('');
  const [password, setPassword] = useState('');
  const [error, setError] = useState('');
  const [busy, setBusy] = useState(false);

  async function submit(e: React.FormEvent) {
    e.preventDefault();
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

  return (
    <main className="auth">
      <form className="auth-card" onSubmit={submit}>
        <div className="logo"><BookOpen /></div>
        <small className="eyebrow">{college} KNOWLEDGE ASSISTANT</small>
        <h1>{mode === 'login' ? 'Welcome back' : 'Create your account'}</h1>
        <p>Answers about fees, syllabus, faculty, placements and more — grounded in official {college} sources.</p>
        {registrationOpen && (
          <div className="tabs" role="tablist">
            <button type="button" role="tab" aria-selected={mode === 'login'} className={mode === 'login' ? 'on' : ''} onClick={() => setMode('login')}>Sign in</button>
            <button type="button" role="tab" aria-selected={mode === 'register'} className={mode === 'register' ? 'on' : ''} onClick={() => setMode('register')}>Register</button>
          </div>
        )}
        <label>
          Username
          <input required minLength={3} maxLength={64} autoComplete="username" value={username} onChange={(e) => setUsername(e.target.value)} placeholder="e.g. pranjal.l" />
        </label>
        <label>
          Password
          <input required minLength={mode === 'register' ? 8 : 1} type="password" autoComplete={mode === 'login' ? 'current-password' : 'new-password'}
            value={password} onChange={(e) => setPassword(e.target.value)} placeholder={mode === 'register' ? 'At least 8 characters' : 'Your password'} />
        </label>
        {error && <div className="error" role="alert">{error}</div>}
        <button className="primary wide" disabled={busy}>
          {busy && <Loader2 size={16} className="spin" />}
          {mode === 'login' ? 'Sign in' : 'Create account'}
        </button>
        <div className="fineprint">Your chats are private to your account. This assistant is not an official college authority — confirm important decisions with the college office.</div>
      </form>
    </main>
  );
}
