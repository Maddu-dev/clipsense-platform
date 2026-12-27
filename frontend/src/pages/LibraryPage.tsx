import { useEffect, useState } from 'react';
import { Link } from 'react-router-dom';
import { api, formatTime } from '../api';
import { StatusBadge } from '../components/StatusBadge';
import type { MediaListItem } from '../types';

export function LibraryPage() {
  const [items, setItems] = useState<MediaListItem[]>([]);
  const [query, setQuery] = useState('');
  const [topic, setTopic] = useState('');
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState('');

  useEffect(() => {
    setLoading(true);
    const handle = setTimeout(() => {
      api
        .listMedia(query.trim() || undefined, topic || undefined)
        .then((data) => {
          setItems(data);
          setError('');
        })
        .catch((err: Error) => setError(err.message))
        .finally(() => setLoading(false));
    }, 200);
    return () => clearTimeout(handle);
  }, [query, topic]);

  return (
    <div>
      <div className="row" style={{ marginBottom: 20 }}>
        <div>
          <h1 style={{ fontSize: '2rem', marginBottom: 6 }}>Video Library</h1>
          <p className="muted" style={{ margin: 0 }}>
            Curated samples are always available; uploaded videos appear here as they progress.
          </p>
        </div>
        <Link to="/upload" className="btn btn-secondary">
          Upload a video
        </Link>
      </div>

      <div className="toolbar">
        <input
          className="input"
          placeholder="Search by title or description…"
          value={query}
          onChange={(e) => setQuery(e.target.value)}
          aria-label="Search videos"
          data-testid="library-search"
        />
        {topic && (
          <button type="button" className="btn btn-secondary" onClick={() => setTopic('')}>
            Topic: {topic} ✕
          </button>
        )}
      </div>

      {error && <div className="banner banner-error">{error}</div>}
      {loading && items.length === 0 ? (
        <p className="muted">Loading videos…</p>
      ) : items.length === 0 ? (
        <div className="empty">
          <p>No videos match your search.</p>
          <button type="button" className="btn btn-secondary" onClick={() => { setQuery(''); setTopic(''); }}>
            Clear filters
          </button>
        </div>
      ) : (
        <div className="video-grid">
          {items.map((item) => (
            <article key={item.id} className="video-card" data-testid={`video-card-${item.id}`}>
              <Link to={`/videos/${item.id}`} className="thumb-wrap" aria-label={`Open ${item.title}`}>
                {(item.thumbnail_playback_url ?? item.thumbnail_uri) ? (
                  <img
                    src={item.thumbnail_playback_url ?? item.thumbnail_uri ?? undefined}
                    alt={`Thumbnail for ${item.title}`}
                    loading="lazy"
                  />
                ) : (
                  <div className="thumb-placeholder">▶</div>
                )}
                {item.duration_seconds > 0 && (
                  <span className="duration-pill">{formatTime(item.duration_seconds)}</span>
                )}
              </Link>
              <div className="video-card-body">
                <div className="row">
                  <StatusBadge status={item.status} />
                  {item.is_sample && <span className="small muted">Curated sample</span>}
                </div>
                <Link to={`/videos/${item.id}`}>
                  <h3>{item.title}</h3>
                </Link>
                <p>{item.description}</p>
                <div className="topics">
                  {item.topics.map((t) => (
                    <button
                      key={t}
                      type="button"
                      className="topic"
                      onClick={() => setTopic(t)}
                      aria-label={`Filter by topic ${t}`}
                    >
                      {t}
                    </button>
                  ))}
                </div>
              </div>
            </article>
          ))}
        </div>
      )}
    </div>
  );
}
