import { formatTime } from '../api';
import type { Chapter } from '../types';

interface Props {
  chapters: Chapter[];
  currentTime: number;
  onSeek: (seconds: number) => void;
}

export function ChapterList({ chapters, currentTime, onSeek }: Props) {
  if (!chapters.length) {
    return <p className="muted small">Chapters will appear once summarization completes.</p>;
  }
  return (
    <div className="chapter-list">
      {chapters.map((ch) => {
        const active = currentTime >= ch.start_seconds && currentTime < ch.end_seconds;
        return (
          <button
            key={ch.id}
            type="button"
            className={`chapter-item${active ? ' active' : ''}`}
            onClick={() => onSeek(ch.start_seconds)}
            data-testid={`chapter-${ch.chapter_index}`}
          >
            <span className="timestamp">{formatTime(ch.start_seconds)}</span>
            <span>
              <strong>{ch.title}</strong>
              <p>{ch.summary}</p>
            </span>
          </button>
        );
      })}
    </div>
  );
}
