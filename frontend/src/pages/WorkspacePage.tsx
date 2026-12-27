import { useCallback, useEffect, useRef, useState } from 'react';
import { Link, useParams } from 'react-router-dom';
import { api } from '../api';
import { ChapterList } from '../components/ChapterList';
import { StatusBadge } from '../components/StatusBadge';
import { TranscriptPanel } from '../components/TranscriptPanel';
import { VideoPlayer, type VideoPlayerHandle } from '../components/VideoPlayer';
import type { MediaDetail } from '../types';

export function WorkspacePage() {
  const { id } = useParams<{ id: string }>();
  const [media, setMedia] = useState<MediaDetail | null>(null);
  const [currentTime, setCurrentTime] = useState(0);
  const [error, setError] = useState('');
  const playerRef = useRef<VideoPlayerHandle>(null);
  const latestMediaRef = useRef<MediaDetail | null>(null);

  const seekTo = useCallback((seconds: number) => {
    playerRef.current?.seekTo(seconds);
    setCurrentTime(seconds);
  }, []);

  useEffect(() => {
    if (!id) return;
    let cancelled = false;
    const load = () =>
      api
        .getMedia(id)
        .then((m) => {
          if (cancelled) return;
          latestMediaRef.current = m;
          setMedia(m);
          setError('');
        })
        .catch((err: Error) => {
          if (!cancelled) setError(err.message);
        });

    load();
    const interval = setInterval(() => {
      const status = latestMediaRef.current?.status;
      if (status && ['ready', 'failed'].includes(status)) {
        clearInterval(interval);
        return;
      }
      load();
    }, 3000);
    return () => {
      cancelled = true;
      clearInterval(interval);
    };
  }, [id]);

  if (error) {
    return (
      <div className="banner banner-error">
        {error} <Link to="/library">← Back to library</Link>
      </div>
    );
  }
  if (!media) return <p className="muted">Loading workspace…</p>;

  const isProcessing = !['ready', 'failed'].includes(media.status);

  return (
    <div className="stack">
      <div>
        <Link to="/library" className="muted small">
          ← Back to library
        </Link>
        <div className="row" style={{ marginTop: 8 }}>
          <h1 style={{ fontSize: '1.8rem', margin: 0 }}>{media.title}</h1>
          <StatusBadge status={media.status} />
        </div>
        <p className="muted">{media.description}</p>
      </div>

      {isProcessing && (
        <div className="banner banner-info" role="status">
          <span className="spinner" />
          <span>
            This video is currently <strong>{media.status}</strong>. Progress updates automatically;
            existing results stay readable.
          </span>
        </div>
      )}
      {media.status === 'failed' && (
        <div className="banner banner-error" role="alert">
          Processing did not complete. Check the processing dashboard for attempt details.
        </div>
      )}

      <div className="workspace">
        <div className="stack">
          <VideoPlayer
            ref={playerRef}
            src={media.playback_url ?? media.media_uri}
            poster={media.thumbnail_playback_url ?? media.thumbnail_uri}
            onTimeUpdate={setCurrentTime}
          />
          <section className="card">
            <h2>AI Summary</h2>
            <p style={{ color: 'var(--text)', fontSize: '0.98rem' }}>
              {media.summary || 'Summary will be generated once transcription completes.'}
            </p>
            {media.topics.length > 0 && (
              <div className="topics" style={{ marginTop: 12 }}>
                {media.topics.map((t) => (
                  <span key={t} className="topic">
                    {t}
                  </span>
                ))}
              </div>
            )}
          </section>
          <section className="card">
            <h2>Chapters</h2>
            <ChapterList chapters={media.chapters} currentTime={currentTime} onSeek={seekTo} />
          </section>
        </div>

        <div className="stack">
          <TranscriptPanel
            mediaId={media.id}
            segments={media.segments}
            currentTime={currentTime}
            onSeek={seekTo}
          />
          <section className="card">
            <h2>Processing Metadata</h2>
            <table className="meta-table">
              <tbody>
                <tr><td>Media ID</td><td className="mono">{media.id}</td></tr>
                <tr><td>App version</td><td>{media.app_version || '—'}</td></tr>
                <tr><td>Worker version</td><td>{media.worker_version || '—'}</td></tr>
                <tr><td>Pipeline version</td><td>{media.pipeline_version || '—'}</td></tr>
                <tr><td>Transcription</td><td>{media.transcribe_model || '—'}</td></tr>
                <tr><td>Summary model</td><td>{media.summary_model || '—'}</td></tr>
                <tr><td>Embedding model</td><td>{media.embedding_model || '—'}</td></tr>
                <tr><td>Source & license</td><td>{media.source_uri}<br /><span className="muted small">{media.license}</span></td></tr>
              </tbody>
            </table>
          </section>
        </div>
      </div>
    </div>
  );
}
