import { useEffect, useRef, useState } from 'react';
import ReactMarkdown from 'react-markdown';
import remarkGfm from 'remark-gfm';
import { ArrowUp, Check, Copy, ExternalLink, FileSpreadsheet, FileText, Globe, Presentation, RotateCcw, Sparkles, Square } from 'lucide-react';
import { Citation, Message, fmtMs } from '../api';

/** Turn [n] markers into links that the Markdown renderer shows as citation chips. */
export function linkCitations(text: string, citations: Citation[]): string {
  return text.replace(/\[(\d+)\](?!\()/g, (_m, n) => {
    const c = citations.find((x) => x.ref === Number(n));
    return c ? `[${n}](${c.url} "cite")` : '';
  });
}

const STAGES = ['Understanding your question…', 'Searching official PCCOE sources…', 'Checking the evidence…', 'Writing a cited answer…'];

function FormatIcon({ format }: { format?: string }) {
  if (format === 'pdf' || format === 'docx' || format === 'doc') return <FileText size={14} />;
  if (format === 'xlsx' || format === 'xls' || format === 'csv') return <FileSpreadsheet size={14} />;
  if (format === 'pptx' || format === 'ppt') return <Presentation size={14} />;
  return <Globe size={14} />;
}

function Citations({ items, relatedOnly }: { items: Citation[]; relatedOnly?: boolean }) {
  if (!items.length) return null;
  return (
    <div className="mt-4 border-t border-slate-200 pt-3 dark:border-slate-800">
      <p className="mb-2 text-[11px] font-semibold uppercase tracking-wider text-slate-400">{relatedOnly ? 'Possibly related official pages' : 'Sources'}</p>
      <div className="grid gap-2 sm:grid-cols-2">
        {items.map((c) => {
          let host = 'uploaded document';
          try { host = new URL(c.source_url || c.url).hostname.replace(/^www\./, ''); } catch { /* upload:// */ }
          return (
            <a key={c.ref} href={c.url.startsWith('upload://') ? undefined : c.url} target="_blank" rel="noreferrer" title={c.snippet}
              className="group flex gap-3 rounded-xl border border-slate-200 bg-white p-3 text-sm transition hover:border-brand-500 hover:shadow-sm dark:border-slate-800 dark:bg-slate-900">
              <span className="grid h-6 w-6 shrink-0 place-items-center rounded-md bg-brand-100 text-xs font-bold text-brand-700 dark:bg-brand-800 dark:text-brand-100">{c.ref}</span>
              <span className="min-w-0 flex-1">
                <span className="line-clamp-1 font-medium text-slate-800 dark:text-slate-100">{decodeURIComponent(c.title)}</span>
                <span className="mt-0.5 flex items-center gap-1.5 text-xs text-slate-500">
                  <FormatIcon format={c.format} /> <span className="truncate">{host}</span>
                  {c.location && <span className="shrink-0 rounded bg-slate-100 px-1.5 py-0.5 font-medium text-slate-600 dark:bg-slate-800 dark:text-slate-300">{c.location}</span>}
                  {c.section && <span className="shrink-0 rounded bg-slate-100 px-1.5 py-0.5 text-slate-600 dark:bg-slate-800 dark:text-slate-300">§ {c.section}</span>}
                </span>
              </span>
              <ExternalLink size={14} className="mt-1 shrink-0 text-slate-400 group-hover:text-brand-600" />
            </a>
          );
        })}
      </div>
    </div>
  );
}

function AssistantMessage({ m, onRetry, onPick }: { m: Message; onRetry?: () => void; onPick?: (text: string) => void }) {
  const [copied, setCopied] = useState(false);
  const [stage, setStage] = useState(0);
  useEffect(() => {
    if (!m.pending) return;
    const t = setInterval(() => setStage((s) => Math.min(s + 1, STAGES.length - 1)), 1600);
    return () => clearInterval(t);
  }, [m.pending]);
  if (m.pending) {
    return (
      <div className="flex items-center gap-2 py-2 text-sm text-slate-500" aria-live="polite">
        <span className="dot h-1.5 w-1.5 rounded-full bg-brand-500" /><span className="dot h-1.5 w-1.5 rounded-full bg-brand-500 [animation-delay:.15s]" />
        <span className="dot h-1.5 w-1.5 rounded-full bg-brand-500 [animation-delay:.3s]" /> <span className="ml-1">{STAGES[stage]}</span>
      </div>
    );
  }
  const total = m.meta?.timings?.total_ms;
  return (
    <div>
      <div className={`prose-answer ${m.failed ? 'text-red-600 dark:text-red-400' : ''}`}>
        <ReactMarkdown remarkPlugins={[remarkGfm]} components={{
          a: ({ href, title, children }) => title === 'cite'
            ? <a className="cite" href={href} target="_blank" rel="noreferrer">{children}</a>
            : <a href={href} target="_blank" rel="noreferrer">{children}</a>,
        }}>{linkCitations(m.content, m.citations || [])}</ReactMarkdown>
      </div>
      {m.failed && onRetry && (
        <button onClick={onRetry} className="mt-2 inline-flex items-center gap-1.5 rounded-lg border border-slate-300 px-3 py-1.5 text-sm hover:bg-slate-100 dark:border-slate-700 dark:hover:bg-slate-800">
          <RotateCcw size={14} /> Try again
        </button>
      )}
      {onPick && Array.isArray(m.meta?.options) && m.meta.options.length > 0 && (
        <div className="mt-3 flex flex-wrap gap-2">
          {(m.meta.options as string[]).map((o) => (
            <button key={o} onClick={() => onPick(o)}
              className="rounded-full border border-brand-200 bg-brand-50 px-3 py-1 text-sm font-medium text-brand-700 hover:bg-brand-600 hover:text-white dark:border-brand-700 dark:bg-brand-900 dark:text-brand-100">
              {o}
            </button>
          ))}
        </div>
      )}
      <Citations items={m.citations || []} relatedOnly={m.meta?.related_only} />
      {!m.failed && (
        <div className="mt-2 flex items-center gap-3 text-xs text-slate-400">
          <button onClick={() => { navigator.clipboard?.writeText(m.content.replace(/\[\d+\]/g, '')); setCopied(true); setTimeout(() => setCopied(false), 1500); }}
            className="inline-flex items-center gap-1 rounded-md px-1.5 py-1 hover:bg-slate-100 hover:text-slate-600 dark:hover:bg-slate-800" aria-label="Copy answer">
            {copied ? <Check size={13} /> : <Copy size={13} />} {copied ? 'Copied' : 'Copy'}
          </button>
          {total !== undefined && <span>{fmtMs(total)}</span>}
          {m.meta?.cache === 'hit' && <span>· cached</span>}
          {m.meta?.route === 'abstain' && <span>· not verified in sources</span>}
        </div>
      )}
    </div>
  );
}

type Props = {
  college: string; username: string; messages: Message[]; busy: boolean; loading: boolean; suggestions: string[];
  onSend: (t: string) => void; onCancel: () => void; onRetry: () => void;
};

export default function Chat({ college, username, messages, busy, loading, suggestions, onSend, onCancel, onRetry }: Props) {
  const [draft, setDraft] = useState('');
  const end = useRef<HTMLDivElement>(null);
  const input = useRef<HTMLTextAreaElement>(null);
  useEffect(() => { end.current?.scrollIntoView({ behavior: 'smooth', block: 'end' }); }, [messages]);
  useEffect(() => { input.current?.focus(); }, [loading]);
  useEffect(() => {
    const el = input.current;
    if (el) { el.style.height = 'auto'; el.style.height = Math.min(el.scrollHeight, 200) + 'px'; }
  }, [draft]);

  function send(t = draft) {
    const text = t.trim();
    if (!text || busy) return;
    setDraft('');
    onSend(text);
  }

  return (
    <section className="flex min-h-0 flex-1 flex-col">
      <div className="scrollbar-thin flex-1 overflow-y-auto">
        {loading ? (
          <p className="mt-20 text-center text-sm text-slate-400">Loading conversation…</p>
        ) : messages.length === 0 ? (
          <div className="mx-auto flex max-w-3xl flex-col items-center px-5 py-14 text-center">
            <span className="grid h-14 w-14 place-items-center rounded-2xl bg-brand-800 shadow-lg shadow-brand-800/20"><Sparkles className="text-accent-400" /></span>
            <h1 className="mt-6 font-display text-3xl font-extrabold tracking-tight sm:text-4xl">Hi {username}, what would you like to know?</h1>
            <p className="mt-3 max-w-xl text-slate-500">Ask anything about {college}. I search the official website and its documents, and every answer cites its source.</p>
            <div className="mt-10 grid w-full gap-3 sm:grid-cols-2">
              {suggestions.map((s) => (
                <button key={s} onClick={() => send(s)}
                  className="rounded-xl border border-slate-200 bg-white px-4 py-3.5 text-left text-sm text-slate-700 shadow-sm transition hover:-translate-y-0.5 hover:border-brand-500 hover:shadow dark:border-slate-800 dark:bg-slate-900 dark:text-slate-200">
                  {s}
                </button>
              ))}
            </div>
          </div>
        ) : (
          <div className="mx-auto max-w-3xl space-y-8 px-4 py-8 sm:px-6">
            {messages.map((m, i) => m.role === 'user' ? (
              <div key={i} className="flex justify-end">
                <div className="max-w-[85%] whitespace-pre-wrap rounded-2xl rounded-br-md bg-brand-700 px-4 py-2.5 text-[15px] text-white shadow-sm">{m.content}</div>
              </div>
            ) : (
              <div key={i} className="flex gap-3">
                <span className="grid h-8 w-8 shrink-0 place-items-center rounded-lg bg-brand-800"><Sparkles size={15} className="text-accent-400" /></span>
                <div className="min-w-0 flex-1 pt-0.5"><AssistantMessage m={m} onRetry={i === messages.length - 1 ? onRetry : undefined} onPick={i === messages.length - 1 && !busy ? onSend : undefined} /></div>
              </div>
            ))}
            <div ref={end} />
          </div>
        )}
      </div>
      <div className="border-t border-slate-200 bg-slate-50/80 px-4 pb-4 pt-3 backdrop-blur dark:border-slate-800 dark:bg-slate-950/80">
        <div className="mx-auto max-w-3xl">
          <div className="flex items-end gap-2 rounded-2xl border border-slate-300 bg-white p-2 pl-4 shadow-sm focus-within:border-brand-500 focus-within:ring-2 focus-within:ring-brand-100 dark:border-slate-700 dark:bg-slate-900 dark:focus-within:ring-brand-800">
            <textarea ref={input} rows={1} maxLength={2000} value={draft} onChange={(e) => setDraft(e.target.value)} aria-label="Message"
              onKeyDown={(e) => { if (e.key === 'Enter' && !e.shiftKey && !e.nativeEvent.isComposing) { e.preventDefault(); send(); } }}
              placeholder={`Ask about ${college} — admissions, fees, HODs, exams, syllabus…`}
              className="max-h-[200px] flex-1 resize-none bg-transparent py-2 text-[15px] outline-none placeholder:text-slate-400" />
            {busy ? (
              <button onClick={onCancel} aria-label="Stop" className="grid h-10 w-10 place-items-center rounded-xl bg-slate-200 text-slate-700 hover:bg-slate-300 dark:bg-slate-700 dark:text-slate-100"><Square size={15} /></button>
            ) : (
              <button onClick={() => send()} disabled={!draft.trim()} aria-label="Send"
                className="grid h-10 w-10 place-items-center rounded-xl bg-brand-700 text-white transition hover:bg-brand-800 disabled:bg-slate-200 disabled:text-slate-400 dark:disabled:bg-slate-800"><ArrowUp size={18} /></button>
            )}
          </div>
          <p className="mt-2 text-center text-xs text-slate-400">Answers come from official {college} sources but can still be incomplete or outdated — check the cited source for anything important.</p>
        </div>
      </div>
    </section>
  );
}
