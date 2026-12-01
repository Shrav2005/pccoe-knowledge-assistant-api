import { ReactNode } from 'react';

export function Card({ title, children, className = '', action }: { title?: string; children: ReactNode; className?: string; action?: ReactNode }) {
  return (
    <section className={`rounded-2xl border border-slate-200 bg-white p-5 shadow-sm dark:border-slate-800 dark:bg-slate-900 ${className}`}>
      {(title || action) && (
        <div className="mb-4 flex items-center justify-between gap-3">
          {title && <h3 className="font-display text-sm font-bold uppercase tracking-wide text-slate-500">{title}</h3>}
          {action}
        </div>
      )}
      {children}
    </section>
  );
}

export function Stat({ label, value, hint, tone = 'default' }: { label: string; value: ReactNode; hint?: string; tone?: 'default' | 'good' | 'warn' | 'bad' }) {
  const color = { default: 'text-slate-900 dark:text-slate-100', good: 'text-emerald-600', warn: 'text-amber-600', bad: 'text-red-600' }[tone];
  return (
    <div className="rounded-xl bg-slate-50 p-3 dark:bg-slate-800/60">
      <p className={`font-display text-2xl font-bold tabular-nums ${color}`}>{value ?? '—'}</p>
      <p className="mt-0.5 text-xs font-medium text-slate-500">{label}</p>
      {hint && <p className="mt-0.5 text-[11px] text-slate-400">{hint}</p>}
    </div>
  );
}

export function Badge({ children, tone = 'default' }: { children: ReactNode; tone?: string }) {
  const map: Record<string, string> = {
    default: 'bg-slate-100 text-slate-600 dark:bg-slate-800 dark:text-slate-300',
    indexed: 'bg-emerald-50 text-emerald-700 dark:bg-emerald-950 dark:text-emerald-300', succeeded: 'bg-emerald-50 text-emerald-700 dark:bg-emerald-950 dark:text-emerald-300',
    running: 'bg-blue-50 text-blue-700 dark:bg-blue-950 dark:text-blue-300', fetching: 'bg-blue-50 text-blue-700 dark:bg-blue-950 dark:text-blue-300',
    pending: 'bg-amber-50 text-amber-700 dark:bg-amber-950 dark:text-amber-300', queued: 'bg-amber-50 text-amber-700 dark:bg-amber-950 dark:text-amber-300',
    paused: 'bg-amber-50 text-amber-700 dark:bg-amber-950 dark:text-amber-300', parsed: 'bg-sky-50 text-sky-700 dark:bg-sky-950 dark:text-sky-300',
    failed: 'bg-red-50 text-red-700 dark:bg-red-950 dark:text-red-300', excluded: 'bg-slate-100 text-slate-500 dark:bg-slate-800 dark:text-slate-400',
    cancelled: 'bg-slate-100 text-slate-500 dark:bg-slate-800 dark:text-slate-400',
  };
  return <span className={`inline-flex items-center rounded-md px-2 py-0.5 text-xs font-medium ${map[tone] ?? map.default}`}>{children}</span>;
}

export function Table({ head, rows, empty = 'Nothing to show yet.' }: { head: string[]; rows: ReactNode[][]; empty?: string }) {
  return (
    <div className="overflow-x-auto">
      <table className="w-full text-left text-sm">
        <thead><tr className="border-b border-slate-200 text-xs uppercase tracking-wide text-slate-400 dark:border-slate-800">{head.map((h) => <th key={h} className="px-3 py-2 font-semibold">{h}</th>)}</tr></thead>
        <tbody>
          {rows.length === 0 && <tr><td colSpan={head.length} className="px-3 py-8 text-center text-slate-400">{empty}</td></tr>}
          {rows.map((r, i) => <tr key={i} className="border-b border-slate-100 last:border-0 dark:border-slate-800/60">{r.map((c, j) => <td key={j} className="px-3 py-2 align-top">{c}</td>)}</tr>)}
        </tbody>
      </table>
    </div>
  );
}

export const num = (n: any) => (n === null || n === undefined ? '—' : Number(n).toLocaleString('en-IN'));
export const when = (iso?: string | null) => (iso ? new Date(iso).toLocaleString() : '—');
