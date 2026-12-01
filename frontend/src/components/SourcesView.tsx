import { useCallback, useEffect, useRef, useState } from 'react';
import { FileText, Globe, Loader2, RefreshCw, Search, Square, Upload } from 'lucide-react';
import { api, Source, User } from '../api';

type Status = {
  running: boolean; message: string; current_url: string; processed: number; saved: number; unchanged: number; failed: number;
  skipped: number; robots_blocked: number; queue: Record<string, number>; interval_hours: number; max_pages: number;
};
type Stats = { sources: number; chunks: number; embedded_chunks: number; last_indexed: string | null; provider: string; by_kind: Record<string, number> };
type Coverage = { by_category: { category: string; sources: number; pdfs: number }[]; by_host: { host: string; sources: number }[]; low_quality_sources: number };
type Run = { id: number; started_at: string; finished_at: string | null; trigger: string; processed: number; saved: number; failed: number; message: string };

export default function SourcesView({ user }: { user: User }) {
  const [status, setStatus] = useState<Status | null>(null);
  const [stats, setStats] = useState<Stats | null>(null);
  const [coverage, setCoverage] = useState<Coverage | null>(null);
  const [runs, setRuns] = useState<Run[]>([]);
  const [items, setItems] = useState<Source[]>([]);
  const [total, setTotal] = useState(0);
  const [q, setQ] = useState('');
  const [category, setCategory] = useState('');
  const [notice, setNotice] = useState('');
  const [uploading, setUploading] = useState(false);
  const fileInput = useRef<HTMLInputElement>(null);

  const loadStatus = useCallback(async () => {
    try {
      const [s, st] = await Promise.all([api<Status>('/scraper/status'), api<Stats>('/stats')]);
      setStatus(s);
      setStats(st);
    } catch { /* keep last values */ }
  }, []);

  const loadAll = useCallback(async () => {
    loadStatus();
    try {
      const [cov, hist] = await Promise.all([api<Coverage>('/coverage'), api<Run[]>('/scraper/history')]);
      setCoverage(cov);
      setRuns(hist);
    } catch { /* ignore */ }
  }, [loadStatus]);

  const loadSources = useCallback(async () => {
    const params = new URLSearchParams({ q, category, limit: '200' });
    try {
      const r = await api<{ total: number; items: Source[] }>('/sources?' + params);
      setItems(r.items);
      setTotal(r.total);
    } catch { /* ignore */ }
  }, [q, category]);

  useEffect(() => { loadAll(); }, [loadAll]);
  useEffect(() => { const t = setTimeout(loadSources, 250); return () => clearTimeout(t); }, [loadSources]);
  useEffect(() => {
    const t = setInterval(() => { loadStatus(); if (status?.running) loadSources(); }, status?.running ? 3000 : 15000);
    return () => clearInterval(t);
  }, [loadStatus, loadSources, status?.running]);

  async function sync() {
    setNotice('');
    try { await api('/scraper/sync', { body: {} }); setNotice('Synchronisation started.'); loadStatus(); }
    catch (e) { setNotice((e as Error).message); }
  }
  async function stop() {
    try { await api('/scraper/stop', { body: {} }); setNotice('Stopping after the current page…'); } catch (e) { setNotice((e as Error).message); }
  }
  async function upload(file: File) {
    setUploading(true);
    setNotice('');
    const form = new FormData();
    form.append('file', file);
    try {
      const r = await api<{ status: string; title: string }>('/ingest', { form });
      setNotice(`Indexed “${r.title}” (${r.status}).`);
      loadSources();
      loadAll();
    } catch (e) {
      setNotice((e as Error).message);
    } finally {
      setUploading(false);
      if (fileInput.current) fileInput.current.value = '';
    }
  }

  const pending = status?.queue?.pending ?? 0;
  return (
    <section className="sources">
      <div className="sources-title">
        <div>
          <small className="eyebrow">KNOWLEDGE BASE</small>
          <h1>Sources &amp; coverage</h1>
          <p>Official pages and documents the assistant can answer from. Coverage is only as complete as the crawl.</p>
        </div>
        {user.is_admin && (
          <div className="actions">
            <input ref={fileInput} type="file" hidden accept=".pdf,.docx,.pptx,.xlsx,.csv,.txt,.md,.html" onChange={(e) => e.target.files?.[0] && upload(e.target.files[0])} />
            <button className="secondary" onClick={() => fileInput.current?.click()} disabled={uploading}>
              {uploading ? <Loader2 size={15} className="spin" /> : <Upload size={15} />}Upload
            </button>
            {status?.running
              ? <button className="secondary" onClick={stop}><Square size={14} />Stop</button>
              : <button className="primary" onClick={sync}><RefreshCw size={15} />Sync now</button>}
          </div>
        )}
      </div>
      {notice && <div className="notice">{notice}</div>}

      <div className="stat-grid">
        <div className="stat"><b>{stats?.sources ?? '—'}</b><span>sources indexed</span></div>
        <div className="stat"><b>{stats?.chunks ?? '—'}</b><span>searchable passages</span></div>
        <div className="stat"><b>{stats ? Math.round((100 * stats.embedded_chunks) / Math.max(1, stats.chunks)) + '%' : '—'}</b><span>with semantic vectors</span></div>
        <div className="stat"><b>{pending}</b><span>pages queued</span></div>
      </div>

      <div className={`crawl-status ${status?.running ? 'live' : ''}`}>
        <div>
          <b>{status?.running && <Loader2 size={14} className="spin" />} {status?.message ?? 'Loading…'}</b>
          <span>
            {status ? `${status.processed} processed · ${status.saved} new/changed · ${status.unchanged} unchanged · ${status.failed} failed · ${status.robots_blocked} blocked by robots.txt` : ''}
          </span>
          {status?.running && status.current_url && <small className="mono">{status.current_url}</small>}
        </div>
        <i>{status?.interval_hours ? `Auto-sync every ${status.interval_hours} h` : 'Auto-sync off'}</i>
      </div>

      {coverage && (
        <div className="coverage">
          <div>
            <small className="label">BY TOPIC</small>
            <div className="chips">
              {coverage.by_category.map((c) => (
                <button key={c.category} className={category === c.category ? 'on' : ''} onClick={() => setCategory(category === c.category ? '' : c.category)}>
                  {c.category} <span>{c.sources}</span>
                </button>
              ))}
            </div>
          </div>
          <div>
            <small className="label">BY HOST</small>
            <div className="chips static">{coverage.by_host.map((h) => <span key={h.host}>{h.host || 'uploads'} <span>{h.sources}</span></span>)}</div>
          </div>
        </div>
      )}

      <div className="source-search">
        <Search size={15} />
        <input value={q} onChange={(e) => setQ(e.target.value)} placeholder="Filter by title or URL" aria-label="Filter sources" />
        <span>{total} shown</span>
      </div>
      <div className="source-list">
        <div className="list-head"><span>SOURCE</span><span>TOPIC</span><span>PASSAGES</span></div>
        {items.length === 0 ? (
          <div className="empty"><FileText size={26} /><b>No sources yet</b><span>{user.is_admin ? 'Run a sync to index the official site.' : 'An administrator needs to run the first sync.'}</span></div>
        ) : items.map((s) => (
          <a className="source-row" href={s.url.startsWith('upload://') ? undefined : s.url} target="_blank" rel="noreferrer" key={s.id}>
            <span className="src">
              {s.kind === 'PDF' ? <FileText size={15} /> : <Globe size={15} />}
              <span>
                <b>{decodeURIComponent(s.title)}</b>
                <small>{s.url.replace(/^https?:\/\//, '')}{s.extraction_quality === 'low' ? ' · low text quality' : ''}</small>
              </span>
            </span>
            <span className="tag">{s.category}</span>
            <span>{s.chunks}</span>
          </a>
        ))}
      </div>

      {runs.length > 0 && (
        <div className="runs">
          <small className="label">RECENT SYNC RUNS</small>
          {runs.slice(0, 6).map((r) => (
            <div key={r.id} className="run">
              <span>{new Date(r.started_at.replace(' ', 'T') + 'Z').toLocaleString()}</span>
              <span>{r.trigger}</span>
              <span>{r.processed} processed · {r.saved} new/changed · {r.failed} failed</span>
              <span className="muted">{r.message}</span>
            </div>
          ))}
        </div>
      )}
      <p className="fineprint">Provider: {stats?.provider ?? '…'}. Last indexed: {stats?.last_indexed ?? '—'}.</p>
    </section>
  );
}
