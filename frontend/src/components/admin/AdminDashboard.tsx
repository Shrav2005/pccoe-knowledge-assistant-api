import { useCallback, useEffect, useRef, useState } from 'react';
import { CheckCircle2, Loader2, Pause, Play, RefreshCw, Search, Square, Upload, X, XCircle } from 'lucide-react';
import { api, fmtMs } from '../../api';
import { Badge, Card, Stat, Table, num, when } from './ui';

type Tab = 'overview' | 'coverage' | 'sources' | 'jobs' | 'evaluation' | 'queries';
const TABS: [Tab, string][] = [['overview', 'Overview'], ['coverage', 'Coverage'], ['sources', 'Sources'], ['jobs', 'Jobs'], ['evaluation', 'Evaluation'], ['queries', 'Queries']];

export default function AdminDashboard() {
  const [tab, setTab] = useState<Tab>('overview');
  const [notice, setNotice] = useState<{ ok: boolean; text: string } | null>(null);
  const flash = (ok: boolean, text: string) => { setNotice({ ok, text }); setTimeout(() => setNotice(null), 6000); };
  return (
    <div className="scrollbar-thin flex-1 overflow-y-auto">
      <div className="mx-auto max-w-7xl p-4 sm:p-6">
        <div className="mb-5 flex flex-wrap gap-1 rounded-xl bg-slate-200/60 p-1 dark:bg-slate-800/60" role="tablist">
          {TABS.map(([k, label]) => (
            <button key={k} role="tab" aria-selected={tab === k} onClick={() => setTab(k)}
              className={`rounded-lg px-3.5 py-1.5 text-sm font-medium transition ${tab === k ? 'bg-white shadow-sm dark:bg-slate-700' : 'text-slate-500 hover:text-slate-800 dark:hover:text-slate-200'}`}>{label}</button>
          ))}
        </div>
        {notice && (
          <div className={`mb-4 flex items-center gap-2 rounded-xl px-4 py-3 text-sm ${notice.ok ? 'bg-emerald-50 text-emerald-800 dark:bg-emerald-950 dark:text-emerald-200' : 'bg-red-50 text-red-800 dark:bg-red-950 dark:text-red-200'}`}>
            {notice.ok ? <CheckCircle2 size={16} /> : <XCircle size={16} />}{notice.text}
          </div>
        )}
        {tab === 'overview' && <Overview />}
        {tab === 'coverage' && <Coverage />}
        {tab === 'sources' && <Sources flash={flash} />}
        {tab === 'jobs' && <Jobs flash={flash} />}
        {tab === 'evaluation' && <Evaluation flash={flash} />}
        {tab === 'queries' && <Queries />}
      </div>
    </div>
  );
}

function usePoll<T>(path: string, ms = 5000) {
  const [data, setData] = useState<T | null>(null);
  const [error, setError] = useState('');
  const load = useCallback(() => api<T>(path).then((d) => { setData(d); setError(''); }).catch((e) => setError(e.message)), [path]);
  useEffect(() => { load(); const t = setInterval(load, ms); return () => clearInterval(t); }, [load, ms]);
  return { data, error, reload: load };
}

function Overview() {
  const { data: o, error } = usePoll<any>('/admin/overview', 5000);
  if (error) return <p className="text-red-600">{error}</p>;
  if (!o) return <p className="text-slate-400">Loading…</p>;
  const d = o.discovery.by_status, ix = o.indexing, ex = o.extraction, r = o.retrieval;
  return (
    <div className="grid gap-5 lg:grid-cols-2">
      <Card title="Source discovery">
        <div className="grid grid-cols-2 gap-3 sm:grid-cols-4">
          <Stat label="Discovered URLs" value={num(o.discovery.total)} />
          <Stat label="Indexed" value={num(d.indexed)} tone="good" />
          <Stat label="Pending" value={num((d.pending ?? 0) + (d.fetching ?? 0) + (d.discovered ?? 0))} tone="warn" />
          <Stat label="Parsed, no text yet" value={num(d.parsed)} />
          <Stat label="Failed" value={num(d.failed)} tone={d.failed ? 'bad' : 'default'} />
          <Stat label="Excluded" value={num(d.excluded)} />
          <Stat label="Dynamic pages" value={num(o.discovery.dynamic)} />
          <Stat label="Dynamic, unverified" value={num(o.discovery.unverified)} />
        </div>
      </Card>
      <Card title="Documents">
        <div className="grid grid-cols-2 gap-3 sm:grid-cols-4">
          {['html', 'pdf', 'docx', 'xlsx', 'pptx', 'doc', 'xls', 'png', 'jpg', 'webp'].filter((f) => o.documents.by_format[f]).map((f) => (
            <Stat key={f} label={f.toUpperCase()} value={num(o.documents.by_format[f])} />
          ))}
          <Stat label="Download failures" value={num(o.documents.download_failures)} tone={o.documents.download_failures ? 'bad' : 'default'} />
        </div>
        <div className="mt-3 flex flex-wrap gap-1.5">{Object.entries(o.documents.by_status).map(([k, v]) => <Badge key={k} tone={k === 'indexed' ? 'indexed' : 'default'}>{k}: {num(v)}</Badge>)}</div>
      </Card>
      <Card title="Extraction (pages / slides / sheets)">
        <div className="grid grid-cols-2 gap-3 sm:grid-cols-4">
          <Stat label="Total units" value={num(ex.total)} />
          <Stat label="Extracted" value={num(ex.extracted)} tone="good" />
          <Stat label="Awaiting OCR" value={num(ex.needs_ocr)} tone={ex.needs_ocr ? 'warn' : 'default'} />
          <Stat label="OCR'd" value={num(ex.ocr)} />
          <Stat label="Low-confidence OCR" value={num(ex.low_confidence)} tone={ex.low_confidence ? 'warn' : 'default'} />
          <Stat label="Failed" value={num(ex.failed)} tone={ex.failed ? 'bad' : 'default'} />
          <Stat label="Empty (no text)" value={num(ex.empty)} />
          <Stat label="Missing pages" value={num(ex.missing_pages)} tone={ex.missing_pages ? 'bad' : 'good'} />
        </div>
      </Card>
      <Card title="Indexing">
        <div className="grid grid-cols-2 gap-3 sm:grid-cols-4">
          <Stat label="Eligible chunks" value={num(ix.eligible)} />
          <Stat label="Embedded" value={num(ix.embedded)} tone="good" hint={ix.eligible ? `${Math.round((100 * ix.embedded) / ix.eligible)}%` : undefined} />
          <Stat label="Missing embeddings" value={num(ix.pending)} tone={ix.pending ? 'warn' : 'good'} />
          <Stat label="Failed embeddings" value={num(ix.failed)} tone={ix.failed ? 'bad' : 'default'} />
          <Stat label="FTS records" value={num(ix.fts)} />
          <Stat label="Vector records" value={num(ix.vectors)} />
          <Stat label="Parent chunks" value={num(ix.parents)} />
          <Stat label="Model mismatch" value={num(ix.vector_model_mismatch)} tone={ix.vector_model_mismatch ? 'bad' : 'good'} />
        </div>
        <p className="mt-3 text-xs text-slate-400">Embedding model: {ix.embedding_model} · KB version {o.kb_version}</p>
      </Card>
      <Card title="Retrieval & answers" className="lg:col-span-2">
        <div className="grid grid-cols-2 gap-3 sm:grid-cols-4 lg:grid-cols-8">
          <Stat label="Questions" value={num(r.total)} hint={`${num(r.last_24h)} in 24 h`} />
          <Stat label="Median latency" value={fmtMs(r.p50_ms)} />
          <Stat label="p95 latency" value={fmtMs(r.p95_ms)} />
          <Stat label="Grounded" value={num(r.grounded)} tone="good" />
          <Stat label="No-answer rate" value={`${Math.round(r.no_answer_rate * 100)}%`} />
          <Stat label="Answer cache hit rate" value={`${Math.round(r.cache_hit_rate * 100)}%`} />
          <Stat label="Citation failures" value={num(r.citation_failures)} tone={r.citation_failures ? 'warn' : 'good'} />
          <Stat label="Evaluation" value={o.evaluation ? `${o.evaluation.summary.passed}/${o.evaluation.summary.scored}` : '—'} />
        </div>
        <div className="mt-4 flex flex-wrap gap-2 text-xs text-slate-500">
          <span className="font-semibold">Avg stage time (7 d):</span>
          {Object.entries(r.avg_stage_ms || {}).map(([k, v]) => <Badge key={k}>{k}: {v === null ? '—' : fmtMs(Number(v))}</Badge>)}
          <span className="ml-2 font-semibold">Redis:</span>
          {Object.entries(o.cache?.namespaces || {}).map(([k, v]: any) => <Badge key={k}>{k} hit {Math.round(v.hit_rate * 100)}%</Badge>)}
          {!o.cache?.available && <Badge tone="failed">unavailable — PostgreSQL fallback</Badge>}
        </div>
      </Card>
    </div>
  );
}

function Coverage() {
  const { data: c } = usePoll<any>('/admin/coverage', 15000);
  if (!c) return <p className="text-slate-400">Loading…</p>;
  return (
    <div className="grid gap-5 lg:grid-cols-2">
      <Card title="By host" className="lg:col-span-2">
        <Table head={['Host', 'Total', 'Indexed', 'Pending', 'Failed', 'Excluded']}
          rows={c.by_host.map((h: any) => [h.domain, num(h.total), num(h.indexed), num(h.pending), num(h.failed), num(h.excluded)])} />
      </Card>
      <Card title="By category"><Table head={['Category', 'Documents', 'PDFs', 'Chunks']} rows={c.by_category.map((x: any) => [x.category, num(x.documents), num(x.pdfs), num(x.chunks)])} /></Card>
      <Card title="By department"><Table head={['Department', 'Documents']} rows={c.by_department.map((x: any) => [x.name, num(x.documents)])} /></Card>
      <Card title="Exclusion reasons"><Table head={['Reason', 'URLs']} rows={c.exclusions.map((x: any) => [x.reason, num(x.n)])} /></Card>
      <Card title="Failure reasons"><Table head={['Reason', 'URLs']} rows={c.failures.map((x: any) => [x.reason, num(x.n)])} /></Card>
    </div>
  );
}

function Sources({ flash }: { flash: (ok: boolean, t: string) => void }) {
  const [status, setStatus] = useState('');
  const [fmt, setFmt] = useState('');
  const [q, setQ] = useState('');
  const [offset, setOffset] = useState(0);
  const [data, setData] = useState<any>(null);
  const [detail, setDetail] = useState<any>(null);
  const [uploading, setUploading] = useState(false);
  const file = useRef<HTMLInputElement>(null);
  const load = useCallback(() => {
    const p = new URLSearchParams({ status, fmt, q, offset: String(offset), limit: '50' });
    api('/admin/sources?' + p).then(setData).catch((e) => flash(false, e.message));
  }, [status, fmt, q, offset, flash]);
  useEffect(() => { const t = setTimeout(load, 250); return () => clearTimeout(t); }, [load]);

  async function upload(f: File) {
    setUploading(true);
    const form = new FormData();
    form.append('file', f);
    try {
      const r = await api<any>('/admin/upload', { form, timeoutMs: 300000 });
      flash(true, `Indexed ${f.name}: ${r.chunks ?? 0} chunks`);
      load();
    } catch (e) { flash(false, (e as Error).message); }
    finally { setUploading(false); if (file.current) file.current.value = ''; }
  }
  const select = 'rounded-lg border border-slate-300 bg-white px-2.5 py-2 text-sm dark:border-slate-700 dark:bg-slate-900';
  return (
    <Card>
      <div className="mb-4 flex flex-wrap items-center gap-2">
        <div className="flex flex-1 items-center gap-2 rounded-lg border border-slate-300 bg-white px-3 dark:border-slate-700 dark:bg-slate-900">
          <Search size={15} className="text-slate-400" />
          <input value={q} onChange={(e) => { setQ(e.target.value); setOffset(0); }} placeholder="Filter by URL or title" className="w-full bg-transparent py-2 text-sm outline-none" />
        </div>
        <select value={status} onChange={(e) => { setStatus(e.target.value); setOffset(0); }} className={select} aria-label="Status">
          <option value="">All statuses</option>{['indexed', 'parsed', 'pending', 'fetching', 'failed', 'excluded', 'discovered'].map((s) => <option key={s}>{s}</option>)}
        </select>
        <select value={fmt} onChange={(e) => { setFmt(e.target.value); setOffset(0); }} className={select} aria-label="Format">
          <option value="">All formats</option>{['html', 'pdf', 'docx', 'doc', 'xlsx', 'xls', 'pptx', 'ppt', 'csv', 'png', 'jpg', 'webp'].map((s) => <option key={s}>{s}</option>)}
        </select>
        <input ref={file} type="file" hidden onChange={(e) => e.target.files?.[0] && upload(e.target.files[0])} />
        <button onClick={() => file.current?.click()} disabled={uploading} className="inline-flex items-center gap-1.5 rounded-lg border border-slate-300 px-3 py-2 text-sm font-medium hover:bg-slate-100 dark:border-slate-700 dark:hover:bg-slate-800">
          {uploading ? <Loader2 size={15} className="animate-spin" /> : <Upload size={15} />} Upload document
        </button>
      </div>
      <Table head={['Source', 'Status', 'Format', 'Pages', 'Chunks', 'Fetched']} rows={(data?.items || []).map((s: any) => [
        <button className="max-w-md text-left" onClick={() => api(`/admin/sources/${s.id}`).then(setDetail)}>
          <span className="line-clamp-1 font-medium text-brand-700 hover:underline dark:text-brand-200">{s.title || s.url}</span>
          <span className="line-clamp-1 text-xs text-slate-400">{s.url}</span>
          {(s.failure_reason || s.exclusion_reason) && <span className="line-clamp-1 text-xs text-red-500">{s.failure_reason || s.exclusion_reason}</span>}
        </button>,
        <Badge tone={s.status}>{s.status}</Badge>, s.file_format ?? '—',
        s.expected_units ? `${s.extracted_units}/${s.expected_units}` : '—', num(s.chunks), when(s.last_fetched_at)])} />
      <div className="mt-3 flex items-center justify-between text-sm text-slate-500">
        <span>{num(data?.total)} sources</span>
        <div className="flex gap-2">
          <button disabled={offset === 0} onClick={() => setOffset(Math.max(0, offset - 50))} className="rounded-lg border border-slate-300 px-3 py-1 disabled:opacity-40 dark:border-slate-700">Previous</button>
          <button disabled={!data || offset + 50 >= data.total} onClick={() => setOffset(offset + 50)} className="rounded-lg border border-slate-300 px-3 py-1 disabled:opacity-40 dark:border-slate-700">Next</button>
        </div>
      </div>
      {detail && <SourceDetail d={detail} onClose={() => setDetail(null)} />}
    </Card>
  );
}

function SourceDetail({ d, onClose }: { d: any; onClose: () => void }) {
  const s = d.source, doc = d.document;
  return (
    <div className="fixed inset-0 z-50 flex justify-end bg-slate-900/40" onClick={onClose}>
      <div className="scrollbar-thin h-full w-full max-w-2xl overflow-y-auto bg-white p-6 shadow-2xl dark:bg-slate-900" onClick={(e) => e.stopPropagation()}>
        <div className="flex items-start justify-between gap-3">
          <div><h3 className="font-display text-lg font-bold">{s.title || 'Untitled'}</h3><a href={s.url} target="_blank" rel="noreferrer" className="break-all text-sm text-brand-600">{s.url}</a></div>
          <button onClick={onClose} className="rounded-lg p-2 hover:bg-slate-100 dark:hover:bg-slate-800" aria-label="Close"><X size={18} /></button>
        </div>
        <dl className="mt-4 grid grid-cols-2 gap-x-4 gap-y-2 text-sm">
          {[['Status', s.status], ['Crawl', s.crawl_status], ['Extraction', s.extraction_status], ['Indexing', s.indexing_status], ['HTTP', s.http_status],
            ['Depth', s.depth], ['Discovered via', s.discovered_via], ['Dynamic', s.is_dynamic ? (s.dynamic_verified ? 'rendered' : 'render failed') : 'no'],
            ['Fetched', when(s.last_fetched_at)], ['Changed', when(s.last_changed_at)]].map(([k, v]) => (
            <div key={k as string}><dt className="text-xs text-slate-400">{k}</dt><dd className="font-medium">{String(v ?? '—')}</dd></div>))}
        </dl>
        {(s.failure_reason || s.exclusion_reason) && <p className="mt-3 rounded-lg bg-red-50 p-3 text-sm text-red-700 dark:bg-red-950 dark:text-red-300">{s.failure_reason || s.exclusion_reason}</p>}
        {doc && (
          <>
            <h4 className="mt-6 text-sm font-bold uppercase tracking-wide text-slate-500">Document</h4>
            <p className="mt-1 text-sm">{doc.file_format.toUpperCase()} · {num(doc.file_size)} bytes · {doc.extraction_method} · quality {Math.round(doc.extraction_quality * 100)}% · OCR {doc.ocr_status} · {doc.processing_status}</p>
            <p className="text-sm text-slate-500">Units {doc.extracted_units}/{doc.expected_units}{doc.missing_units?.length ? ` · missing ${doc.missing_units.join(', ')}` : ''}{doc.ocr_units?.length ? ` · OCR pages ${doc.ocr_units.length}` : ''}</p>
            {doc.error && <p className="mt-2 text-sm text-amber-700">{doc.error}</p>}
            <h4 className="mt-6 text-sm font-bold uppercase tracking-wide text-slate-500">Pages / units ({d.units.length})</h4>
            <div className="mt-2 max-h-64 space-y-1 overflow-y-auto text-xs">
              {d.units.map((u: any) => (
                <div key={u.unit_type + u.unit_number} className="rounded-md bg-slate-50 p-2 dark:bg-slate-800/60">
                  <b>{u.unit_type} {u.unit_number}</b> · <Badge tone={u.status === 'extracted' ? 'indexed' : u.status === 'failed' ? 'failed' : 'pending'}>{u.status}</Badge> · {u.extraction_method} · {num(u.char_count)} chars{u.ocr_confidence ? ` · OCR ${Math.round(u.ocr_confidence * 100)}%` : ''}
                  <p className="mt-1 line-clamp-2 text-slate-500">{u.preview}</p>
                </div>))}
            </div>
            <h4 className="mt-6 text-sm font-bold uppercase tracking-wide text-slate-500">Chunks ({d.chunks.length})</h4>
            <div className="mt-2 space-y-2 text-xs">
              {d.chunks.map((c: any) => (
                <div key={c.id} className="rounded-md border border-slate-200 p-2 dark:border-slate-800">
                  <p className="text-slate-400">#{c.chunk_index} · {c.level} · {c.unit_number ? `unit ${c.unit_number}` : ''} {c.section_ref && `· § ${c.section_ref}`} · {c.token_count} tok · emb {c.embedding_status}
                    {c.departments?.length ? ` · ${c.departments.join(', ')}` : ''}{c.semesters?.length ? ` · sem ${c.semesters.join(',')}` : ''}</p>
                  {c.heading && <p className="font-semibold">{c.heading}</p>}
                  <p className="whitespace-pre-wrap text-slate-600 dark:text-slate-300">{c.content}</p>
                </div>))}
            </div>
          </>
        )}
      </div>
    </div>
  );
}

const JOB_BUTTONS: [string, string, Record<string, any>][] = [
  ['crawl', 'Start incremental sync', { resync: true }], ['retry_failed', 'Retry failed URLs', {}], ['ocr', 'Run OCR on scanned pages', {}],
  ['embed', 'Repair missing embeddings', {}], ['reprocess', 'Re-extract & re-index stored documents', {}], ['evaluate', 'Run evaluation', {}],
];

function Jobs({ flash }: { flash: (ok: boolean, t: string) => void }) {
  const { data: jobs, reload } = usePoll<any[]>('/admin/jobs', 4000);
  const [logs, setLogs] = useState<{ id: number; rows: any[] } | null>(null);
  async function start(type: string, params: Record<string, any>) {
    try { const r = await api<any>('/admin/jobs', { body: { job_type: type, params } }); flash(true, `Job ${r.job_id} queued`); reload(); }
    catch (e) { flash(false, (e as Error).message); }
  }
  async function control(id: number, action: string) {
    try { const r = await api<any>(`/admin/jobs/${id}/${action}`, { body: {} }); flash(true, `Job ${id}: ${r.status}`); reload(); }
    catch (e) { flash(false, (e as Error).message); }
  }
  return (
    <div className="space-y-5">
      <Card title="Actions">
        <div className="flex flex-wrap gap-2">
          {JOB_BUTTONS.map(([type, label, params]) => (
            <button key={type} onClick={() => start(type, params)} className="inline-flex items-center gap-1.5 rounded-lg bg-brand-700 px-3.5 py-2 text-sm font-semibold text-white hover:bg-brand-800">
              <RefreshCw size={14} /> {label}
            </button>))}
        </div>
        <p className="mt-3 text-xs text-slate-400">Jobs run in the worker process. A sync revisits known pages with conditional requests and only re-indexes what changed. Paused jobs resume where they stopped.</p>
      </Card>
      <Card title="Jobs">
        <Table head={['#', 'Type', 'Status', 'Progress', 'Started', 'Finished', '']} rows={(jobs || []).map((j) => [
          j.id, <span>{j.job_type}<br /><span className="text-xs text-slate-400">{j.trigger}</span></span>, <Badge tone={j.status}>{j.status}</Badge>,
          <span className="text-xs text-slate-500">{Object.entries(j.progress || {}).filter(([k, v]) => typeof v !== 'object' && v).slice(0, 8).map(([k, v]) => `${k}: ${v}`).join(' · ')}
            {j.error && <span className="block text-red-500">{j.error}</span>}</span>,
          when(j.started_at), when(j.finished_at),
          <div className="flex gap-1">
            {['running', 'queued'].includes(j.status) && <button title="Pause" onClick={() => control(j.id, 'pause')} className="rounded p-1.5 hover:bg-slate-100 dark:hover:bg-slate-800"><Pause size={14} /></button>}
            {['paused', 'pausing'].includes(j.status) && <button title="Resume" onClick={() => control(j.id, 'resume')} className="rounded p-1.5 hover:bg-slate-100 dark:hover:bg-slate-800"><Play size={14} /></button>}
            {['running', 'queued', 'paused'].includes(j.status) && <button title="Cancel" onClick={() => control(j.id, 'cancel')} className="rounded p-1.5 hover:bg-slate-100 dark:hover:bg-slate-800"><Square size={14} /></button>}
            <button onClick={() => api<any[]>(`/admin/jobs/${j.id}/logs`).then((rows) => setLogs({ id: j.id, rows }))} className="rounded px-2 py-1 text-xs text-brand-600 hover:bg-slate-100 dark:hover:bg-slate-800">Logs</button>
          </div>])} />
      </Card>
      {logs && (
        <Card title={`Job ${logs.id} logs`} action={<button onClick={() => setLogs(null)} className="text-sm text-slate-500">Close</button>}>
          <div className="max-h-80 overflow-y-auto font-mono text-xs">
            {logs.rows.length === 0 && <p className="text-slate-400">No log entries.</p>}
            {logs.rows.map((l, i) => <p key={i} className={l.level === 'error' ? 'text-red-600' : l.level === 'warning' ? 'text-amber-600' : ''}>{when(l.ts)} {l.message}</p>)}
          </div>
        </Card>
      )}
    </div>
  );
}

function Evaluation({ flash }: { flash: (ok: boolean, t: string) => void }) {
  const { data } = usePoll<any>('/admin/evaluations', 10000);
  const run = data?.runs?.[0];
  return (
    <div className="space-y-5">
      <Card title="Latest evaluation" action={<button onClick={() => api('/admin/jobs', { body: { job_type: 'evaluate', params: {} } }).then(() => flash(true, 'Evaluation queued')).catch((e) => flash(false, e.message))}
        className="rounded-lg bg-brand-700 px-3 py-1.5 text-sm font-semibold text-white">Run now</button>}>
        {!run ? <p className="text-sm text-slate-400">No evaluation has been run yet.</p> : (
          <div className="grid grid-cols-2 gap-3 sm:grid-cols-4">
            <Stat label="Passed" value={`${run.summary.passed}/${run.summary.scored}`} tone={run.summary.passed === run.summary.scored ? 'good' : 'warn'} />
            <Stat label="Median latency" value={fmtMs(run.summary.median_latency_ms)} />
            <Stat label="Skipped" value={run.summary.skipped?.length ?? 0} />
            <Stat label="Run at" value={<span className="text-sm">{when(run.started_at)}</span>} />
          </div>)}
      </Card>
      <Card title="Cases">
        <Table head={['Case', 'Query', 'Route', 'Result', 'Checks', 'Latency']} rows={(data?.latest_results || []).map((r: any) => [
          r.case_id, <span className="line-clamp-2 max-w-xs">{r.query || '—'}</span>, r.route,
          r.route === 'skipped' ? <Badge>skipped</Badge> : r.passed ? <Badge tone="succeeded">pass</Badge> : <Badge tone="failed">fail</Badge>,
          <span className="text-xs">{Object.entries(r.checks || {}).map(([k, v]) => <span key={k} className={v === true ? 'text-emerald-600' : v === 'partial' ? 'text-amber-600' : 'text-red-600'}>{k} </span>)}</span>,
          fmtMs(r.latency_ms)])} />
      </Card>
    </div>
  );
}

function Queries() {
  const { data } = usePoll<any[]>('/admin/queries', 10000);
  const [trace, setTrace] = useState<any>(null);
  return (
    <>
      <Card title="Recent questions — click one to see how it was answered">
        <Table head={['Question', 'Route', 'Evidence', 'Citations', 'Latency', 'When']} rows={(data || []).map((q) => [
          <button className="line-clamp-2 max-w-md text-left text-brand-700 hover:underline dark:text-brand-200"
            onClick={() => api(`/admin/queries/${q.id}`).then(setTrace)}>{q.question}</button>,
          <Badge>{q.route}</Badge>, q.evidence_status ?? (q.grounded ? 'grounded' : '—'),
          `${q.citation_count}${q.citation_failures ? ` (${q.citation_failures} flagged)` : ''}`, fmtMs(q.total_ms) + (q.cache_hit ? ' · cached' : ''), when(q.created_at)])} />
      </Card>
      {trace && <QueryTrace t={trace} onClose={() => setTrace(null)} />}
    </>
  );
}

function QueryTrace({ t, onClose }: { t: any; onClose: () => void }) {
  const tr = t.trace || {};
  const plan = tr.plan || {};
  const section = 'mt-5 text-sm font-bold uppercase tracking-wide text-slate-500';
  return (
    <div className="fixed inset-0 z-50 flex justify-end bg-slate-900/40" onClick={onClose}>
      <div className="scrollbar-thin h-full w-full max-w-3xl overflow-y-auto bg-white p-6 text-sm shadow-2xl dark:bg-slate-900" onClick={(e) => e.stopPropagation()}>
        <div className="flex items-start justify-between gap-3">
          <div><p className="text-xs text-slate-400">{when(t.created_at)} · {t.route} · {tr.evidence_status} · {fmtMs(t.total_ms)}</p>
            <h3 className="font-display text-lg font-bold">{t.question}</h3></div>
          <button onClick={onClose} className="rounded-lg p-2 hover:bg-slate-100 dark:hover:bg-slate-800" aria-label="Close"><X size={18} /></button>
        </div>
        <h4 className={section}>Interpretation ({plan.source})</h4>
        <p><b>Normalized:</b> {plan.normalized}</p>
        <p><b>Intent:</b> {plan.intent || '—'} · <b>type</b> {plan.answer_type} · <b>complexity</b> {plan.complexity} · <b>language</b> {plan.language}</p>
        {plan.corrections && Object.keys(plan.corrections).length > 0 && <p><b>Spelling:</b> {Object.entries(plan.corrections).map(([a, b]) => `${a}→${b}`).join(', ')}</p>}
        {plan.departments?.length > 0 && <p><b>Departments:</b> {plan.departments.join(', ')}</p>}
        {plan.planner_error && <p className="text-amber-600">Planner fallback: {plan.planner_error}</p>}
        <h4 className={section}>Generated queries</h4>
        {(plan.subquestions || []).map((s: any, i: number) => (
          <div key={i} className="mt-2"><p className="font-semibold">{i + 1}. {s.question}</p>
            <ul className="ml-4 list-disc">{s.queries.map((q: any, j: number) => <li key={j}><Badge>{q.type}</Badge> {q.text}</li>)}</ul></div>))}
        <h4 className={section}>Retrieved evidence ({tr.retrieval?.candidates ?? 0} candidates{tr.retrieval?.vector_available === false ? ', vector search unavailable' : ''})</h4>
        {(tr.retrieval?.groups || []).map((g: any, i: number) => (
          <div key={i} className="mt-2 rounded-lg border border-slate-200 p-3 dark:border-slate-800">
            <p className="font-semibold">{g.question} <span className="text-xs text-slate-400">best rerank {g.best_rerank} · coverage {g.coverage} · rounds {g.rounds}</span></p>
            {g.top.map((h: any, j: number) => (
              <p key={j} className="mt-1 text-xs"><a href={h.url} target="_blank" rel="noreferrer" className="text-brand-600">{h.title}</a>{h.unit ? ` · p.${h.unit}` : ''} · rerank {h.rerank}
                <span className="block text-slate-400">found by: {(h.found_by || []).join(' | ')}</span></p>))}
          </div>))}
        <h4 className={section}>Generation</h4>
        <p>Model {tr.llm?.model ?? '—'} {tr.llm?.error ? `· error: ${tr.llm.error}` : ''} · context {tr.context?.passages ?? 0} passages / {tr.context?.context_chars ?? 0} chars</p>
        <pre className="mt-1 overflow-x-auto rounded bg-slate-50 p-2 text-xs dark:bg-slate-800">{JSON.stringify(tr.llm?.attempts || [], null, 1)}</pre>
        <h4 className={section}>Validation</h4>
        <pre className="overflow-x-auto rounded bg-slate-50 p-2 text-xs dark:bg-slate-800">{JSON.stringify(tr.validation || {}, null, 1)}</pre>
        <h4 className={section}>Stage timings</h4>
        <div className="flex flex-wrap gap-1">{Object.entries(t.timings || {}).map(([k, v]) => <Badge key={k}>{k}: {fmtMs(Number(v))}</Badge>)}</div>
      </div>
    </div>
  );
}
