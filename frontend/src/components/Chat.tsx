import { useEffect, useRef, useState } from 'react';
import ReactMarkdown from 'react-markdown';
import remarkGfm from 'remark-gfm';
import { ArrowUp, ExternalLink, FileText, Globe, RotateCcw, Sparkles } from 'lucide-react';
import { Citation, Message } from '../api';

const SUGGESTIONS = [
  'Who is the HOD of Computer Engineering?',
  'B.Tech fee structure 2025-26',
  'What scholarships are available?',
  'Anti-ragging committee contact',
  'hostel ki fees kitni hai?',
  'प्रवेश प्रक्रिया काय आहे?',
];

/** Turn [n] markers into links the Markdown renderer can show as citation chips. */
export function linkCitations(text: string, citations: Citation[]): string {
  return text.replace(/\[(\d+)\](?!\()/g, (_m, n) => {
    const c = citations.find((x) => x.ref === Number(n));
    return c ? `[${n}](${c.url} "cite")` : '';
  });
}

function CitationList({ citations }: { citations: Citation[] }) {
  if (!citations.length) return null;
  return (
    <div className="citations">
      <small>SOURCES</small>
      {citations.map((c) => {
        let host = '';
        try { host = new URL(c.url).hostname.replace(/^www\./, ''); } catch { host = 'uploaded document'; }
        return (
          <a key={c.ref} href={c.url} target="_blank" rel="noreferrer" title={c.snippet}>
            <i>{c.ref}</i>
            <span>
              <b>{decodeURIComponent(c.title)}</b>
              <small>
                {c.kind === 'PDF' ? <FileText size={11} /> : <Globe size={11} />} {host}
                {c.page ? ` · page ${c.page}` : ''}
              </small>
            </span>
            <ExternalLink size={13} />
          </a>
        );
      })}
    </div>
  );
}

function Bubble({ m, username, onRetry }: { m: Message; username: string; onRetry?: () => void }) {
  if (m.role === 'user') {
    return (
      <article className="message user">
        <div className="user-bubble">{m.content}</div>
        <div className="bubble-icon user" aria-hidden>{username[0]?.toUpperCase()}</div>
      </article>
    );
  }
  return (
    <article className="message assistant">
      <div className="bubble-icon assistant" aria-hidden><Sparkles size={15} /></div>
      <div className="assistant-body">
        {m.pending ? (
          <div className="thinking"><span /><span /><span /> Searching official sources…</div>
        ) : (
          <>
            <div className={`content ${m.failed ? 'failed' : ''}`}>
              <ReactMarkdown
                remarkPlugins={[remarkGfm]}
                components={{
                  a: ({ href, title, children }) =>
                    title === 'cite' ? (
                      <a className="cite" href={href} target="_blank" rel="noreferrer">{children}</a>
                    ) : (
                      <a href={href} target="_blank" rel="noreferrer">{children}</a>
                    ),
                }}
              >
                {linkCitations(m.content, m.citations || [])}
              </ReactMarkdown>
            </div>
            {m.failed && onRetry && <button className="retry" onClick={onRetry}><RotateCcw size={13} /> Try again</button>}
            <CitationList citations={m.citations || []} />
          </>
        )}
      </div>
    </article>
  );
}

type Props = {
  college: string;
  username: string;
  messages: Message[];
  busy: boolean;
  loading: boolean;
  onSend: (text: string) => void;
  onRetry: () => void;
};

export default function Chat({ college, username, messages, busy, loading, onSend, onRetry }: Props) {
  const [draft, setDraft] = useState('');
  const end = useRef<HTMLDivElement>(null);
  const input = useRef<HTMLTextAreaElement>(null);

  useEffect(() => { end.current?.scrollIntoView({ behavior: 'smooth', block: 'end' }); }, [messages]);
  useEffect(() => { input.current?.focus(); }, [loading]);
  useEffect(() => {
    const el = input.current;
    if (el) { el.style.height = 'auto'; el.style.height = Math.min(el.scrollHeight, 180) + 'px'; }
  }, [draft]);

  function send(text = draft) {
    const t = text.trim();
    if (!t || busy) return;
    setDraft('');
    onSend(t);
  }

  return (
    <section className="chat">
      <div className="scroll">
        {loading ? (
          <div className="center-note">Loading conversation…</div>
        ) : messages.length === 0 ? (
          <div className="welcome">
            <div className="welcome-icon"><Sparkles /></div>
            <small className="eyebrow">YOUR {college} COMPANION</small>
            <h1>What would you like to know?</h1>
            <p>Ask in English, Hindi, Marathi or Hinglish. Every answer links to the official {college} page or PDF it came from.</p>
            <div className="prompts">
              {SUGGESTIONS.map((s) => <button key={s} onClick={() => send(s)}>{s}</button>)}
            </div>
          </div>
        ) : (
          <div className="thread">
            {messages.map((m, i) => (
              <Bubble key={i} m={m} username={username} onRetry={i === messages.length - 1 ? onRetry : undefined} />
            ))}
            <div ref={end} />
          </div>
        )}
      </div>
      <div className="composer-wrap">
        <div className="composer">
          <textarea
            ref={input}
            rows={1}
            maxLength={2000}
            value={draft}
            onChange={(e) => setDraft(e.target.value)}
            onKeyDown={(e) => { if (e.key === 'Enter' && !e.shiftKey && !e.nativeEvent.isComposing) { e.preventDefault(); send(); } }}
            placeholder={`Ask anything about ${college}…`}
            aria-label="Message"
          />
          <button onClick={() => send()} disabled={!draft.trim() || busy} aria-label="Send"><ArrowUp size={18} /></button>
        </div>
        <small>Answers come from official {college} sources and can still be wrong or outdated. Check the linked source for anything important.</small>
      </div>
    </section>
  );
}
