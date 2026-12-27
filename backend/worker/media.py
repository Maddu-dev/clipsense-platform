import asyncio
import json
from pathlib import Path

ALLOWED_CONTENT_TYPES = {
    "video/mp4",
    "video/webm",
    "video/quicktime",
    "video/x-matroska",
    "audio/mpeg",
    "audio/wav",
    "audio/mp4",
    "audio/webm",
}
ALLOWED_EXTENSIONS = {".mp4", ".webm", ".mov", ".mkv", ".mp3", ".wav", ".m4a"}


class MediaValidationError(ValueError):
    """Permanent media problem (not a container, no streams, zero duration)."""


class MediaDurationError(ValueError):
    """Media exceeds configured duration or size limits (permanent)."""


FFMPEG_TIMEOUT_SECONDS = 120


async def probe_media(path: Path) -> dict:
    proc = await asyncio.create_subprocess_exec(
        "ffprobe",
        "-v",
        "error",
        "-show_format",
        "-show_streams",
        "-of",
        "json",
        str(path),
        stdout=asyncio.subprocess.PIPE,
        stderr=asyncio.subprocess.PIPE,
    )
    try:
        stdout, _stderr = await asyncio.wait_for(proc.communicate(), timeout=FFMPEG_TIMEOUT_SECONDS)
    except TimeoutError as exc:
        proc.kill()
        raise MediaValidationError("Media inspection timed out.") from exc
    if proc.returncode != 0:
        raise MediaValidationError("Uploaded file is not a valid media container.")
    try:
        data = json.loads(stdout.decode("utf-8"))
    except json.JSONDecodeError as exc:
        raise MediaValidationError("Unable to inspect media metadata.") from exc
    streams = data.get("streams", [])
    has_av = any(s.get("codec_type") in ("video", "audio") for s in streams)
    if not has_av:
        raise MediaValidationError("Media contains no audio or video stream.")
    fmt = data.get("format", {})
    duration = float(fmt.get("duration") or 0.0)
    if duration <= 0:
        durations = [float(s.get("duration") or 0.0) for s in streams]
        duration = max(durations) if durations else 0.0
    if duration <= 0:
        raise MediaValidationError("Media has zero or unknown duration.")
    return {
        "duration_seconds": duration,
        "format_name": fmt.get("format_name", ""),
        "size_bytes": int(fmt.get("size") or path.stat().st_size),
        "streams": [
            {"codec_type": s.get("codec_type"), "codec_name": s.get("codec_name")}
            for s in streams
        ],
    }


async def extract_audio(video_path: Path, audio_path: Path) -> Path:
    audio_path.parent.mkdir(parents=True, exist_ok=True)
    proc = await asyncio.create_subprocess_exec(
        "ffmpeg",
        "-y",
        "-i",
        str(video_path),
        "-vn",
        "-ac",
        "1",
        "-ar",
        "16000",
        "-c:a",
        "pcm_s16le",
        str(audio_path),
        stdout=asyncio.subprocess.DEVNULL,
        stderr=asyncio.subprocess.PIPE,
    )
    try:
        _, stderr = await asyncio.wait_for(proc.communicate(), timeout=FFMPEG_TIMEOUT_SECONDS)
    except TimeoutError as exc:
        proc.kill()
        raise MediaValidationError("Audio extraction timed out.") from exc
    if proc.returncode != 0 or not audio_path.exists():
        raise MediaValidationError(f"Audio extraction failed: {stderr.decode()[-200:]}")
    return audio_path
