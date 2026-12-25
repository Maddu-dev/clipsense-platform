import { useEffect, useState } from 'react';
import { Link } from 'react-router-dom';
import { api } from '../api';
import { StatusBadge } from '../components/StatusBadge';
import type { DashboardStatus } from '../types';

function jobDuration(start: string | null, end: string | null): string {
  if (!start) return '—';
  const ms = (end ? new Date(end).getTime() : Date.now()) - new Date(start).getTime();
  if (ms < 1000) return `${Math.max(0, Math.round(ms))} ms`;
  return `${(ms / 1000).toFixed(1)} s`;
}

export function DashboardPage() {
  const [data, setData] = useState<DashboardStatus | null>(null);
  const [error, setError] = useState('');

  useEffect(() => {
    let cancelled = false;
    const poll = () =>
      api
        .dashboard()
        .then((d) => {
          if (!cancelled) {
            setData(d);
            setError('');
          }
        })
        .catch((err: Error) => {
          if (!cancelled) setError(err.message);
        });
    poll();
    const t = setInterval(poll, 2000);
    return () => {
      cancelled = true;
      clearInterval(t);
    };
  }, []);

  if (error) return <div className="banner banner-error">{error}</div>;
  if (!data) return <p className="muted">Loading dashboard…</p>;

  const gpuWorker = data.workers.find((w) => w.gpu_available);
  const anyDraining = data.workers.some((w) => w.draining);
  const totals = data.totals;

  return (
    <div className="stack">
      <div>
        <h1 style={{ fontSize: '2rem', marginBottom: 6 }}>Processing Dashboard</h1>
        <p className="muted" style={{ margin: 0 }}>
          Live queue depth, worker stages, job outcomes, versions, and GPU telemetry.
        </p>
      </div>

      {data.offline_message && (
        <div className="banner banner-warn" role="status" data-testid="gpu-offline-banner">
          <span>⚠</span>
          <span>
            <strong>{data.offline_message}</strong> Public browsing, playback, and search are
            unaffected. New uploads are paused so no jobs sit queued indefinitely.
          </span>
        </div>
      )}
      {anyDraining && (
        <div className="banner banner-info" role="status" data-testid="upgrade-banner">
          <span>↻</span>
          <span>
            <strong>Worker upgrade in progress.</strong> Draining workers have stopped claiming new
            jobs; active work is checkpointed and will resume automatically.
          </span>
        </div>
      )}

      <div className="grid-stats">
        <div className="card">
          <p>Queue depth</p>
          <h2 style={{ fontSize: '2rem', margin: '4px 0 0' }} data-testid="queue-depth">
            {data.queue_depth}
          </h2>
        </div>
        <div className="card">
          <p>Active jobs</p>
          <h2 style={{ fontSize: '2rem', margin: '4px 0 0' }}>{data.active_jobs.length}</h2>
        </div>
        <div className="card">
          <p>Oldest queued job</p>
          <h2 style={{ fontSize: '2rem', margin: '4px 0 0' }}>
            {data.oldest_queued_seconds !== null ? `${Math.round(data.oldest_queued_seconds)}s` : '—'}
          </h2>
        </div>
        <div className="card">
          <p>Completed / Dead-lettered</p>
          <h2 style={{ fontSize: '2rem', margin: '4px 0 0' }}>
            {totals.ready || 0} <span className="muted">/</span>{' '}
            <span style={{ color: totals.dead_letter ? 'var(--danger)' : undefined }}>
              {totals.dead_letter || 0}
            </span>
          </h2>
        </div>
      </div>

      <div className="grid-3" style={{ marginTop: 0 }}>
        <section className="card">
          <h2>Versions</h2>
          <table className="meta-table">
            <tbody>
              <tr><td>Application</td><td>v{data.app_version}</td></tr>
              <tr><td>Pipeline</td><td>v{data.pipeline_version}</td></tr>
              <tr><td>Workers</td><td>{data.workers.length ? data.workers.map((w) => `${w.worker_id} (v${w.worker_version}, ${w.mode})`).join(', ') : 'No active workers'}</td></tr>
            </tbody>
          </table>
        </section>
        <section className="card">
          <h2>GPU Availability</h2>
          {gpuWorker ? (
            <>
              <p style={{ color: 'var(--success)', fontWeight: 600 }}>● {gpuWorker.gpu_name || 'NVIDIA GPU'} online</p>
              <p className="small" style={{ marginTop: 10 }}>
                Utilization: {gpuWorker.gpu_utilization_pct?.toFixed(0) ?? 0}%
              </p>
              <div className="progress-track">
                <div className="progress-fill" style={{ width: `${gpuWorker.gpu_utilization_pct ?? 0}%` }} />
              </div>
              <p className="small" style={{ marginTop: 10 }}>
                Memory: {gpuWorker.gpu_memory_used_mb?.toFixed(0) ?? 0} / {gpuWorker.gpu_memory_total_mb?.toFixed(0) ?? 0} MiB
              </p>
              <div className="progress-track">
                <div
                  className="progress-fill"
                  style={{
                    width: `${gpuWorker.gpu_memory_total_mb ? ((gpuWorker.gpu_memory_used_mb || 0) / gpuWorker.gpu_memory_total_mb) * 100 : 0}%`,
                  }}
                />
              </div>
            </>
          ) : (
            <>
              <p style={{ color: 'var(--warning)', fontWeight: 600 }}>○ GPU offline</p>
              <p style={{ marginTop: 8 }}>
                {data.workers.length
                  ? 'CPU mock worker is active; no NVIDIA GPU is attached.'
                  : 'No worker heartbeats received in the last 45 seconds.'}
              </p>
            </>
          )}
        </section>
        <section className="card">
          <h2>Current Processing Stage</h2>
          {data.active_jobs.length ? (
            data.active_jobs.map((j) => (
              <div key={j.id}>
                <StatusBadge status={j.status} />
                <p className="small" style={{ marginTop: 8 }}>
                  Stage: <strong>{j.current_stage || 'leased'}</strong> · Attempt {j.attempt_count}/{j.max_attempts}
                </p>
                <p className="mono small">{j.id}</p>
              </div>
            ))
          ) : (
            <p>Idle — no active GPU computation.</p>
          )}
        </section>
      </div>

      <section className="card">
        <h2>Recent Jobs</h2>
        {data.recent_jobs.length === 0 ? (
          <p>No jobs submitted yet. Curated samples are precomputed and ready to explore.</p>
        ) : (
          <div className="table-wrap">
            <table className="data">
              <thead>
                <tr>
                  <th>Job ID</th>
                  <th>Status</th>
                  <th>Attempts</th>
                  <th>Duration</th>
                  <th>Worker</th>
                  <th>Outcome / Error</th>
                </tr>
              </thead>
              <tbody>
                {data.recent_jobs.map((job) => (
                  <tr key={job.id} data-testid={`job-row-${job.id}`}>
                    <td>
                      <Link to={`/videos/${job.media_id}`} className="mono" style={{ color: 'var(--accent)' }}>
                        {job.id.slice(0, 8)}…
                      </Link>
                    </td>
                    <td><StatusBadge status={job.status} /></td>
                    <td>{job.attempt_count}/{job.max_attempts}</td>
                    <td>{jobDuration(job.started_at, job.completed_at)}</td>
                    <td className="mono">{job.lease_owner || '—'}</td>
                    <td className="small">
                      {job.error_message || (job.status === 'ready' ? 'Committed & acknowledged' : job.next_retry_at ? `Retry at ${new Date(job.next_retry_at).toLocaleTimeString()}` : '—')}
                    </td>
                  </tr>
                ))}
              </tbody>
            </table>
          </div>
        )}
      </section>
    </div>
  );
}
