import type {
  DashboardStatus,
  Job,
  JobDetail,
  MediaDetail,
  MediaListItem,
  PresignResponse,
  SearchResponse,
} from './types';

const TOKEN_KEY = 'clipsense_admin_token';

export function getAdminToken(): string {
  return sessionStorage.getItem(TOKEN_KEY) || '';
}

export function setAdminToken(token: string): void {
  if (token) sessionStorage.setItem(TOKEN_KEY, token);
  else sessionStorage.removeItem(TOKEN_KEY);
}

async function request<T>(path: string, init: RequestInit = {}): Promise<T> {
  const headers = new Headers(init.headers);
  if (init.body && !headers.has('Content-Type')) {
    headers.set('Content-Type', 'application/json');
  }
  const res = await fetch(path, { ...init, headers });
  if (!res.ok) {
    let detail = `Request failed (${res.status})`;
    try {
      const body = await res.json();
      if (body.detail) detail = body.detail;
    } catch {
      // keep default message
    }
    throw new Error(detail);
  }
  if (res.status === 204) return undefined as T;
  return res.json() as Promise<T>;
}

export const api = {
  listMedia: (q?: string, topic?: string) => {
    const params = new URLSearchParams();
    if (q) params.set('q', q);
    if (topic) params.set('topic', topic);
    const qs = params.toString();
    return request<MediaListItem[]>(`/api/v1/media${qs ? `?${qs}` : ''}`);
  },
  getMedia: (id: string) => request<MediaDetail>(`/api/v1/media/${id}`),
  searchTranscript: (id: string, q: string, mode: 'keyword' | 'semantic', signal?: AbortSignal) =>
    request<SearchResponse>(
      `/api/v1/media/${id}/search?q=${encodeURIComponent(q)}&mode=${mode}`,
      { signal },
    ),
  dashboard: () => request<DashboardStatus>('/api/v1/dashboard/status'),
  getJob: (id: string) => request<JobDetail>(`/api/v1/jobs/${id}`),
  retryJob: (id: string) =>
    request<Job>(`/api/v1/jobs/${id}/retry`, {
      method: 'POST',
      headers: { Authorization: `Bearer ${getAdminToken()}` },
    }),
  presignUpload: (body: {
    filename: string;
    content_type: string;
    size_bytes: number;
    title: string;
    description: string;
    idempotency_key: string;
  }) =>
    request<PresignResponse>('/api/v1/uploads/presign', {
      method: 'POST',
      headers: { Authorization: `Bearer ${getAdminToken()}` },
      body: JSON.stringify(body),
    }),
  confirmUpload: (mediaId: string, idempotencyKey: string) =>
    request<Job>('/api/v1/uploads/confirm', {
      method: 'POST',
      headers: { Authorization: `Bearer ${getAdminToken()}` },
      body: JSON.stringify({ media_id: mediaId, idempotency_key: idempotencyKey }),
    }),
};

export function formatTime(seconds: number): string {
  if (!Number.isFinite(seconds) || seconds < 0) return '0:00';
  const total = Math.floor(seconds);
  const m = Math.floor(total / 60);
  const s = total % 60;
  return `${m}:${s.toString().padStart(2, '0')}`;
}
