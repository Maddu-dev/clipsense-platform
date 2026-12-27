export type MediaStatus =
  | 'queued'
  | 'transcribing'
  | 'summarizing'
  | 'indexing'
  | 'ready'
  | 'failed';

export type JobStatus = MediaStatus | 'leased' | 'dead_letter';

export interface Segment {
  id: string;
  segment_index: number;
  start_seconds: number;
  end_seconds: number;
  text: string;
}

export interface Chapter {
  id: string;
  chapter_index: number;
  title: string;
  summary: string;
  start_seconds: number;
  end_seconds: number;
}

export interface MediaListItem {
  id: string;
  title: string;
  description: string;
  topics: string[];
  duration_seconds: number;
  status: MediaStatus;
  is_sample: boolean;
  media_uri: string;
  thumbnail_uri: string | null;
  license: string;
  created_at: string;
  playback_url?: string | null;
  thumbnail_playback_url?: string | null;
}

export interface MediaDetail extends MediaListItem {
  source_uri: string | null;
  summary: string | null;
  app_version: string | null;
  worker_version: string | null;
  pipeline_version: string | null;
  transcribe_model: string | null;
  summary_model: string | null;
  embedding_model: string | null;
  updated_at: string;
  segments: Segment[];
  chapters: Chapter[];
}

export interface SearchResult {
  segment_id: string;
  segment_index: number;
  start_seconds: number;
  end_seconds: number;
  text: string;
  score: number;
  match_type: 'keyword' | 'semantic';
}

export interface SearchResponse {
  media_id: string;
  query: string;
  mode: 'keyword' | 'semantic';
  results: SearchResult[];
}

export interface Job {
  id: string;
  media_id: string;
  idempotency_key: string;
  status: JobStatus;
  current_stage: string | null;
  attempt_count: number;
  failure_count: number;
  max_attempts: number;
  lease_owner: string | null;
  lease_expires_at: string | null;
  heartbeat_at: string | null;
  next_retry_at: string | null;
  error_message: string | null;
  queued_at: string;
  started_at: string | null;
  completed_at: string | null;
  created_at: string;
}

export interface JobAttempt {
  id: string;
  attempt_number: number;
  worker_id: string;
  worker_version: string;
  status: string;
  error_message: string | null;
  stage_durations_ms: Record<string, number>;
  started_at: string;
  finished_at: string | null;
}

export interface JobDetail extends Job {
  attempts: JobAttempt[];
  media_title: string | null;
}

export interface WorkerStatus {
  worker_id: string;
  worker_version: string;
  mode: string;
  gpu_available: boolean;
  gpu_name: string | null;
  gpu_utilization_pct: number | null;
  gpu_memory_used_mb: number | null;
  gpu_memory_total_mb: number | null;
  active_job_id: string | null;
  current_stage: string | null;
  draining: boolean;
  model_load_ms: number | null;
  updated_at: string;
}

export interface DashboardStatus {
  live_gpu_enabled: boolean;
  offline_message: string | null;
  queue_depth: number;
  oldest_queued_seconds: number | null;
  active_jobs: Job[];
  recent_jobs: Job[];
  app_version: string;
  pipeline_version: string;
  workers: WorkerStatus[];
  totals: Record<string, number>;
}

export interface PresignResponse {
  media_id: string;
  upload_url: string;
  object_key: string;
  headers: Record<string, string>;
  expires_in: number;
}
