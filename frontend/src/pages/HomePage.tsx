import { useEffect, useState } from 'react';
import { Link } from 'react-router-dom';
import { api } from '../api';
import type { DashboardStatus } from '../types';

export function HomePage() {
  const [status, setStatus] = useState<DashboardStatus | null>(null);

  useEffect(() => {
    api.dashboard().then(setStatus).catch(() => setStatus(null));
  }, []);

  return (
    <div>
      <section className="hero">
        <div className="eyebrow">Asynchronous GPU Video Intelligence · AWS EKS</div>
        <h1>Turn raw video into searchable, chaptered knowledge.</h1>
        <p className="lead">
          ClipSense AI transcribes speech with Faster-Whisper, generates structured summaries and
          chapters, and indexes every segment in pgvector — served on inexpensive CPU infrastructure
          while a single ephemeral GPU processes uploads asynchronously.
        </p>
        <div className="actions">
          <Link to="/library" className="btn btn-primary" data-testid="explore-samples">
            Explore samples →
          </Link>
          <Link to="/dashboard" className="btn btn-secondary">
            View processing dashboard
          </Link>
        </div>
      </section>

      {status && !status.live_gpu_enabled && (
        <div className="banner banner-info" role="status">
          <span>ℹ</span>
          <span>
            <strong>{status.offline_message}</strong> The public sample library, video playback,
            chapters, and keyword/semantic transcript search remain fully available without a GPU.
          </span>
        </div>
      )}

      <section className="grid-3" aria-label="How it works">
        <article className="card">
          <div className="step-num">01 · TRANSCRIBE</div>
          <h3>Timestamped speech-to-text</h3>
          <p>
            FFmpeg validates and extracts audio, then Faster-Whisper produces accurate word-aligned
            transcript segments on an ephemeral NVIDIA GPU worker.
          </p>
        </article>
        <article className="card">
          <div className="step-num">02 · SUMMARIZE</div>
          <h3>Structured summaries & chapters</h3>
          <p>
            A configurable instruct model returns schema-validated JSON with a concise overview,
            topic tags, and timestamped chapters stored with full model provenance.
          </p>
        </article>
        <article className="card">
          <div className="step-num">03 · SEARCH & SEEK</div>
          <h3>Keyword + semantic pgvector search</h3>
          <p>
            Find exact quotes or search by meaning across embedded transcript chunks. Click any
            result, chapter, or segment to jump directly to that moment in the player.
          </p>
        </article>
      </section>

      <section className="card" style={{ marginTop: 24 }}>
        <div className="row">
          <div>
            <h2>Built for reliable single-GPU upgrades</h2>
            <p>
              Durable PostgreSQL jobs, Redis delivery, stage checkpoints, bounded retries, and a
              controlled single-GPU replacement strategy keep browsing and search online during
              upgrades — without paying for two GPUs.
            </p>
          </div>
          <Link to="/dashboard" className="btn btn-secondary">
            Inspect live pipeline →
          </Link>
        </div>
      </section>
    </div>
  );
}
