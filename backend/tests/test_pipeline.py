import json
from pathlib import Path

import pytest

from app.embeddings import FastEmbedEmbedder, HashingEmbedder
from app.schemas import SummaryOutput
from worker.summarize import InstructSummarizer, MockSummarizer
from worker.transcribe import FasterWhisperTranscriber, MockTranscriber, TranscriptionResult


@pytest.mark.asyncio
async def test_mock_transcriber_and_summarizer_produce_valid_schema():
    transcript = await MockTranscriber().transcribe(Path("dummy.wav"))
    assert len(transcript.segments) >= 3
    summary = await MockSummarizer().summarize(transcript)
    assert isinstance(summary, SummaryOutput)
    assert summary.topics
    assert summary.chapters[0].start_seconds == 0.0
    assert summary.chapters[-1].end_seconds <= transcript.duration_seconds


def test_instruct_summarizer_parses_clean_and_fenced_json():
    payload = {
        "summary": "A concise summary of the video content.",
        "topics": ["Kubernetes", "GPU"],
        "chapters": [
            {"title": "Start", "summary": "Intro", "start_seconds": 0, "end_seconds": 5}
        ],
    }
    clean = InstructSummarizer.parse_json_content(json.dumps(payload))
    fenced = InstructSummarizer.parse_json_content(f"```json\n{json.dumps(payload)}\n```")
    assert clean == fenced
    assert clean.topics == ["Kubernetes", "GPU"]


@pytest.mark.parametrize(
    "bad_output",
    [
        "not json at all",
        '{"summary": "short", "topics": [], "chapters": []}',
        json.dumps(
            {
                "summary": "Valid length summary here.",
                "topics": ["GPU"],
                "chapters": [{"title": "Bad", "start_seconds": 10, "end_seconds": 2}],
            }
        ),
        json.dumps(
            {
                "summary": "Valid length summary here.",
                "topics": ["GPU"],
                "chapters": [
                    {"title": "Second", "start_seconds": 10, "end_seconds": 20},
                    {"title": "First", "start_seconds": 0, "end_seconds": 5},
                ],
            }
        ),
    ],
)
def test_instruct_summarizer_rejects_invalid_json_or_schema(bad_output: str):
    with pytest.raises(ValueError):
        InstructSummarizer.parse_json_content(bad_output)


def test_hashing_embedder_is_deterministic_and_normalized():
    embedder = HashingEmbedder()
    v1 = embedder.embed(["Faster-Whisper GPU transcription"])[0]
    v2 = embedder.embed(["Faster-Whisper GPU transcription"])[0]
    assert v1 == v2
    assert len(v1) == 384
    assert abs(sum(x * x for x in v1) - 1.0) < 1e-6


@pytest.mark.slow
def test_fastembed_real_model_semantic_similarity():
    embedder = FastEmbedEmbedder("BAAI/bge-small-en-v1.5")
    vecs = embedder.embed(
        [
            "The GPU worker was deleted during an upgrade.",
            "Pod replacement caused compute to pause.",
            "Sourdough bread requires flour and water.",
        ]
    )
    import numpy as np

    sim_related = float(np.dot(vecs[0], vecs[1]))
    sim_unrelated = float(np.dot(vecs[0], vecs[2]))
    assert sim_related > sim_unrelated + 0.15


@pytest.mark.asyncio
async def test_faster_whisper_interface_mocked(monkeypatch):
    transcriber = FasterWhisperTranscriber("small", "cpu", "int8")

    class FakeSegment:
        start = 0.0
        end = 1.5
        text = " hello world "

    class FakeInfo:
        duration = 1.5

    class FakeModel:
        def transcribe(self, path, **kwargs):
            return iter([FakeSegment()]), FakeInfo()

    monkeypatch.setattr(transcriber, "load", lambda: setattr(transcriber, "_model", FakeModel()))
    result = await transcriber.transcribe(Path("fake.wav"))
    assert result.segments[0].text == "hello world"
    assert result.model_name == "faster-whisper-small"
    _ = TranscriptionResult
