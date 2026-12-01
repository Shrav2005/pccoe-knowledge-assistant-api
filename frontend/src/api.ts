export type User = { id: number; username: string; is_admin: boolean };
export type Citation = {
  ref: number; title: string; url: string; source_url?: string; format?: string; page?: number | null;
  location?: string | null; section?: string | null; heading?: string | null; snippet?: string; chunk_id?: number;
};
export type Message = {
  role: 'user' | 'assistant'; content: string; citations: Citation[]; meta?: Record<string, any>;
  pending?: boolean; failed?: boolean; created_at?: string;
};
export type ConversationSummary = { id: string; title: string; created_at: string; updated_at: string };
export type Me = { user: User | null; registration_open: boolean; college: string; college_full_name: string };

export class ApiError extends Error {
  constructor(message: string, public status: number) { super(message); }
}

type Options = { method?: string; body?: unknown; form?: FormData; signal?: AbortSignal; timeoutMs?: number };

export async function api<T = any>(path: string, opts: Options = {}): Promise<T> {
  const controller = new AbortController();
  const timeout = setTimeout(() => controller.abort('timeout'), opts.timeoutMs ?? 30000);
  opts.signal?.addEventListener('abort', () => controller.abort('cancelled'));
  const init: RequestInit = { method: opts.method ?? (opts.body !== undefined || opts.form ? 'POST' : 'GET'), credentials: 'include', signal: controller.signal };
  if (opts.form) init.body = opts.form;
  else if (opts.body !== undefined) { init.headers = { 'Content-Type': 'application/json' }; init.body = JSON.stringify(opts.body); }
  let res: Response;
  try {
    res = await fetch('/api' + path, init);
  } catch {
    const reason = controller.signal.reason;
    if (reason === 'cancelled') throw new ApiError('Cancelled.', 499);
    if (reason === 'timeout') throw new ApiError('The server took too long to respond. Please try again.', 408);
    throw new ApiError('Cannot reach the server. Check your connection and try again.', 0);
  } finally {
    clearTimeout(timeout);
  }
  const data = await res.json().catch(() => ({}));
  if (!res.ok) {
    let detail = (data as any)?.detail;
    if (Array.isArray(detail)) detail = detail.map((d: any) => d.msg).join('; ');
    throw new ApiError(typeof detail === 'string' ? detail : `Request failed (${res.status})`, res.status);
  }
  return data as T;
}

export function fmtMs(ms?: number) {
  if (ms === undefined || ms === null) return '';
  return ms < 1000 ? `${Math.round(ms)} ms` : `${(ms / 1000).toFixed(1)} s`;
}
