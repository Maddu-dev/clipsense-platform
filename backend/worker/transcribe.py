import asyncio
import time
from pathlib import Path

from pydantic import BaseModel


class TranscriptSegmentData(BaseModel):
    segment_index: int
    start_seconds: float
    end_seconds: float
    text: str


class TranscriptionResult(BaseModel):
    segments: list[TranscriptSegmentData]
    model_name: str
    duration_seconds: float


class MockTranscriber:
    """Implements the transcriber interface without GPU for local dev and tests."""

    model_name = "mock-whisper-v1"
    device_requested = "mock-cpu"
    device_effective = "cpu"

    async def transcribe(self, audio_path: Path) -> TranscriptionResult:
        await asyncio.sleep(0.05)
        segments = [
            TranscriptSegmentData(
                segment_index=0,
                start_seconds=0.0,
                end_seconds=4.0,
                text="Welcome to ClipSense AI, an asynchronous video intelligence platform.",
            ),
            TranscriptSegmentData(
                segment_index=1,
                start_seconds=4.0,
                end_seconds=8.0,
                text="This sample demonstrates GPU transcription, summarization, and semantic search.",
            ),
            TranscriptSegmentData(
                segment_index=2,
                start_seconds=8.0,
                end_seconds=12.0,
                text="Click any transcript segment or chapter to jump directly to that moment.",
            ),
        ]
        return TranscriptionResult(
            segments=segments, model_name=self.model_name, duration_seconds=12.0
        )


class FasterWhisperTranscriber:
    def __init__(self, model_size: str, device: str, compute_type: str) -> None:
        self.model_size = model_size
        self.device = device
        self.compute_type = compute_type
        self.model_name = f"faster-whisper-{model_size}"
        self.device_requested = device
        self.device_effective: str | None = None
        self._model = None

    def load(self) -> None:
        from faster_whisper import WhisperModel

        self._model = WhisperModel(
            self.model_size, device=self.device, compute_type=self.compute_type
        )
        self.device_effective = getattr(self._model, "device", None) or self.device

    async def transcribe(self, audio_path: Path) -> TranscriptionResult:
        if self._model is None:
            await asyncio.to_thread(self.load)
        start = time.perf_counter()

        def _run():
            segments_iter, info = self._model.transcribe(
                str(audio_path), beam_size=5, vad_filter=True, word_timestamps=False
            )
            segs = [
                TranscriptSegmentData(
                    segment_index=i,
                    start_seconds=round(s.start, 3),
                    end_seconds=round(s.end, 3),
                    text=s.text.strip(),
                )
                for i, s in enumerate(segments_iter)
                if s.text.strip()
            ]
            return segs, float(info.duration)

        segments, duration = await asyncio.to_thread(_run)
        if not segments:
            raise RuntimeError("Transcription produced no speech segments.")
        _ = start
        return TranscriptionResult(
            segments=segments, model_name=self.model_name, duration_seconds=duration
        )
