import { forwardRef, useImperativeHandle, useRef } from 'react';

export interface VideoPlayerHandle {
  seekTo: (seconds: number) => void;
}

interface Props {
  src: string;
  poster?: string | null;
  onTimeUpdate?: (seconds: number) => void;
}

export const VideoPlayer = forwardRef<VideoPlayerHandle, Props>(function VideoPlayer(
  { src, poster, onTimeUpdate },
  ref,
) {
  const videoRef = useRef<HTMLVideoElement>(null);

  useImperativeHandle(ref, () => ({
    seekTo(seconds: number) {
      const el = videoRef.current;
      if (!el) return;
      el.currentTime = Math.max(0, seconds);
      void el.play().catch(() => {
        // Browser autoplay policy may block play until user gesture; seeking still applies.
      });
    },
  }));

  return (
    <div className="player-shell">
      <video
        ref={videoRef}
        controls
        preload="metadata"
        poster={poster || undefined}
        src={src}
        onTimeUpdate={(e) => onTimeUpdate?.(e.currentTarget.currentTime)}
        data-testid="video-player"
      >
        Your browser does not support HTML5 video playback.
      </video>
    </div>
  );
});
