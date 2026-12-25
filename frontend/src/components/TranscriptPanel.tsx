import { useEffect, useRef, useState } from 'react';
import { api, formatTime } from '../api';
import type { SearchResult, Segment } from '../types';

interface Props {
  mediaId: string;
  segments: Segment[];
  currentTime: number;
  onSeek: (seconds: number) => void;
}

function highlight(text: string, query: string) {
  const q = query.trim();
  if (!q) return text;
  const idx = text.toLowerCase().indexOf(q.toLowerCase());
  if (idx === -1) return text;
  return (
    <>
      {text.slice(0, idx)}
      <mark>{text.slice(idx, idx + q.length)}</mark>
      {text.slice(idx + q.length)}
    </>
  );
}

export function TranscriptPanel({ mediaId, segments, currentTime, onSeek }: Props) {
  const [query, setQuery] = useState('');
  const [mode, setMode] = useState<'keyword' | 'semantic'>('keyword');
  const [results, setResults] = useState<SearchResult[] | null>(null);
  const [searching, setSearching] = useState(false);
  const [error, setError] = useState('');
  const requestSeq = useRef(0);

  useEffect(() => {
    const q = query.trim();
    const controller = new AbortController();
    const seq = ++requestSeq.current;
    if (!q) {
      setResults(null);
      setSearching(false);
      setError('');
      return () => controller.abort();
    }
    setSearching(true);
    const handle = setTimeout(() => {
      api
        .searchTranscript(mediaId, q, mode, controller.signal)
        .then((res) => {
          if (seq !== requestSeq.current) return;
          setResults(res.results);
          setError('');
        })
        .catch((err: Error) => {
          if (seq !== requestSeq.current || err.name === 'AbortError') return;
          setError(err.message);
        })
        .finally(() => {
          if (seq === requestSeq.current) setSearching(false);
        });
    }, 250);
    return () => {
      clearTimeout(handle);
      controller.abort();
    };
  }, [query, mode, mediaId]);

  const visibleSegments =
    results !== null
      ? results.map((r) => ({
          id: r.segment_id,
          segment_index: r.segment_index,
          start_seconds: r.start_seconds,
          end_seconds: r.end_seconds,
          text: r.text,
          score: r.score,
        }))
      : segments.map((s) => ({ ...s, score: undefined }));

  return (
    <section className="card" aria-label="Transcript">
      <div className="row" style={{ marginBottom: 12 }}>
        <h2 style={{ margin: 0 }}>Transcript</h2>
        <div className="actions" role="group" aria-label="Search mode">
          <button
            type="button"
            className={`btn ${mode === 'keyword' ? 'btn-primary' : 'btn-secondary'}`}
            style={{ padding: '5px 12px', fontSize: '0.82rem' }}
            onClick={() => setMode('keyword')}
            data-testid="mode-keyword"
          >
            Keyword
          </button>
          <button
            type="button"
            className={`btn ${mode === 'semantic' ? 'btn-primary' : 'btn-secondary'}`}
            style={{ padding: '5px 12px', fontSize: '0.82rem' }}
            onClick={() => setMode('semantic')}
            data-testid="mode-semantic"
          >
            Semantic
          </button>
        </div>
      </div>
      <input
        className="input"
        style={{ width: '100%', marginBottom: 12 }}
        placeholder={mode === 'keyword' ? 'Search exact words…' : 'Search by meaning (e.g. “how upgrades work”)…'}
        value={query}
        onChange={(e) => setQuery(e.target.value)}
        aria-label="Search transcript"
        data-testid="transcript-search"
      />
      {searching && <p className="muted small">Searching…</p>}
      {error && <p className="error-text">{error}</p>}
      {!searching && results !== null && results.length === 0 && (
        <p className="muted small">No matching transcript segments.</p>
      )}
      <div className="transcript-list">
        {visibleSegments.map((seg) => {
          const active = currentTime >= seg.start_seconds && currentTime < seg.end_seconds;
          return (
            <button
              key={seg.id}
              type="button"
              className={`segment-item${active ? ' active' : ''}`}
              onClick={() => onSeek(seg.start_seconds)}
              data-testid={`segment-${seg.segment_index}`}
            >
              <span className="timestamp">{formatTime(seg.start_seconds)}</span>
              <p>{mode === 'keyword' && results !== null ? highlight(seg.text, query) : seg.text}</p>
              {seg.score !== undefined && (
                <span className="score">{Math.round(seg.score * 100)}%</span>
              )}
            </button>
          );
        })}
      </div>
    </section>
  );
}
