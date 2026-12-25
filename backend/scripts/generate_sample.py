"""Generate a self-contained, CC0-licensed narrated sample video using FFmpeg + Flite.

No external media downloads are required. The resulting MP4 has real spoken narration
so the real Faster-Whisper GPU worker can also transcribe it during cloud tests.
"""
import asyncio
import shutil
import subprocess
from pathlib import Path

NARRATION = [
    (
        0.0,
        6.0,
        "Welcome to ClipSense AI, an asynchronous video intelligence application running on Amazon EKS.",
        "Asynchronous Video Intelligence on AWS EKS",
        "#0f172a",
    ),
    (
        6.0,
        12.0,
        "A single GPU worker transcribes audio with Faster Whisper, then generates structured summaries and chapters.",
        "Faster-Whisper + Structured Chapters",
        "#1e1b4b",
    ),
    (
        12.0,
        18.0,
        "Transcript chunks are embedded with pgvector, enabling both keyword and semantic search.",
        "pgvector Keyword & Semantic Search",
        "#083344",
    ),
    (
        18.0,
        24.0,
        "During upgrades, browsing and search stay online while submitted jobs resume automatically on the replacement worker.",
        "Zero-Downtime Single-GPU Upgrades",
        "#14532d",
    ),
]


def _run(cmd: list[str]) -> None:
    subprocess.run(cmd, check=True, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)


async def generate_sample(out_dir: Path) -> tuple[Path, Path]:
    out_dir.mkdir(parents=True, exist_ok=True)
    video_path = out_dir / "clipsense-intro.mp4"
    thumb_path = out_dir / "clipsense-intro.jpg"
    if video_path.exists() and thumb_path.exists():
        return video_path, thumb_path

    work = out_dir / ".build"
    if work.exists():
        shutil.rmtree(work)
    work.mkdir(parents=True)

    has_flite = shutil.which("flite") is not None
    audio_inputs: list[str] = []
    for idx, (start, end, text, _, _) in enumerate(NARRATION):
        wav = work / f"seg_{idx}.wav"
        if has_flite:
            _run(["flite", "-t", text, "-o", str(wav)])
            _run(
                [
                    "ffmpeg", "-y", "-i", str(wav),
                    "-af", f"apad=whole_dur={end - start},atrim=0:{end - start}",
                    "-ar", "44100", "-ac", "2", str(work / f"padded_{idx}.wav"),
                ]
            )
        else:
            freq = 440 + idx * 110
            _run(
                [
                    "ffmpeg", "-y", "-f", "lavfi", "-i",
                    f"sine=frequency={freq}:duration={end - start}",
                    "-af", "volume=0.15", "-ar", "44100", "-ac", "2", str(work / f"padded_{idx}.wav"),
                ]
            )
        audio_inputs.extend(["-i", str(work / f"padded_{idx}.wav")])

    concat_inputs = "".join(f"[{i}:a]" for i in range(len(NARRATION)))
    audio_inputs.extend(
        ["-filter_complex", f"{concat_inputs}concat=n={len(NARRATION)}:v=0:a=1[aout]", "-map", "[aout]", str(work / "narration.wav")]
    )
    _run(["ffmpeg", "-y", *audio_inputs])

    slide_inputs: list[str] = []
    filters = []
    for idx, (start, end, _, title, color) in enumerate(NARRATION):
        slide_inputs.extend(["-f", "lavfi", "-i", f"color=c={color}:s=1280x720:d={end - start}:r=30"])
        safe_title = title.replace(":", "\\:").replace("'", "")
        safe_sub = "ClipSense AI  |  Self-generated CC0 sample".replace(":", "\\:")
        filters.append(
            f"[{idx}:v]drawbox=x=80:y=500:w=1120:h=4:color=#38bdf8:t=fill,"
            f"drawtext=text='{safe_title}':fontcolor=white:fontsize=44:x=(w-text_w)/2:y=300,"
            f"drawtext=text='{safe_sub}':fontcolor=#94a3b8:fontsize=24:x=(w-text_w)/2:y=540,"
            f"drawtext=text='%{{pts\\:hms}}':fontcolor=#38bdf8:fontsize=28:x=w-220:y=h-80[v{idx}]"
        )
    vcat = "".join(f"[v{i}]" for i in range(len(NARRATION)))
    filters.append(f"{vcat}concat=n={len(NARRATION)}:v=1:a=0[vout]")
    _run(
        [
            "ffmpeg", "-y", *slide_inputs, "-i", str(work / "narration.wav"),
            "-filter_complex", ";".join(filters),
            "-map", "[vout]", "-map", f"{len(NARRATION)}:a",
            "-c:v", "libx264", "-pix_fmt", "yuv420p", "-preset", "veryfast", "-crf", "26",
            "-c:a", "aac", "-b:a", "96k", "-movflags", "+faststart", "-shortest",
            str(video_path),
        ]
    )
    _run(
        [
            "ffmpeg", "-y", "-ss", "1", "-i", str(video_path),
            "-frames:v", "1", "-q:v", "3", str(thumb_path),
        ]
    )
    shutil.rmtree(work)
    return video_path, thumb_path


if __name__ == "__main__":
    asyncio.run(generate_sample(Path("./artifacts/storage/samples")))
