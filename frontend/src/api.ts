export type User = { id: number; username: string; is_admin: boolean };

export type Citation = {
  ref: number;
  title: string;
  url: string;
  kind: string;
  page?: number | null;
  snippet?: string;
};

export type Message = {
  role: 'user' | 'assistant';
  content: string;
  citations: Citation[];
  meta?: Record<string, unknown>;
  created_at?: string;
  pending?: boolean;
  failed?: boolean;
};

export type ConversationSummary = { id: string; title: string; created_at: string; updated_at: string };

export type Source = {
  id: number;
  title: string;
  url: string;
  kind: string;
  fetched_at: string;
  pages: number;
  extraction_quality: string;
  category: string;
  department: string;
  year: string;
  origin: string;
  chunks: number;
};

export class ApiError extends Error {
  status: number;
  constructor(message: string, status: number) {
    super(message);
    this.status = status;
  }
}

export async function api<T = any>(path: string, options: { method?: string; body?: unknown; form?: FormData } = {}): Promise<T> {
  const init: RequestInit = { method: options.method ?? (options.body || options.form ? 'POST' : 'GET'), credentials: 'include' };
  if (options.form) {
    init.body = options.form;
  } else if (options.body !== undefined) {
    init.headers = { 'Content-Type': 'application/json' };
    init.body = JSON.stringify(options.body);
  }
  let response: Response;
  try {
    response = await fetch('/api' + path, init);
  } catch {
    throw new ApiError('Cannot reach the server. Check your connection and try again.', 0);
  }
  const data = await response.json().catch(() => ({}));
  if (!response.ok) {
    let detail = (data as any)?.detail;
    if (Array.isArray(detail)) detail = detail.map((d: any) => d.msg).join('; ');
    throw new ApiError(typeof detail === 'string' ? detail : `Request failed (${response.status})`, response.status);
  }
  return data as T;
}
