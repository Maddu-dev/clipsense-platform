import type { JobStatus, MediaStatus } from '../types';

const LABELS: Record<string, string> = {
  queued: 'Queued',
  leased: 'Leased',
  transcribing: 'Transcribing',
  summarizing: 'Summarizing',
  indexing: 'Indexing',
  ready: 'Ready',
  failed: 'Failed',
  dead_letter: 'Dead letter',
};

export function StatusBadge({ status }: { status: MediaStatus | JobStatus }) {
  return (
    <span className={`badge badge-${status}`} data-testid={`status-${status}`}>
      {LABELS[status] || status}
    </span>
  );
}
