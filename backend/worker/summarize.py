import asyncio
import json
import logging
import re

import httpx
from pydantic import ValidationError

from app.config import get_settings
from app.schemas import ChapterOutput, SummaryOutput

from .transcribe import TranscriptionResult

logger = logging.getLogger(__name__)

SUMMARY_JSON_SCHEMA = {
    "type": "object",
    "properties": {
        "summary": {"type": "string"},
        "topics": {"type": "array", "items": {"type": "string"}},
        "chapters": {
            "type": "array",
            "items": {
                "type": "object",
                "properties": {
                    "title": {"type": "string"},
                    "summary": {"type": "string"},
                    "start_seconds": {"type": "number"},
                    "end_seconds": {"type": "number"},
                },
                "required": ["title", "summary", "start_seconds", "end_seconds"],
            },
        },
    },
    "required": ["summary", "topics", "chapters"],
}


class MockSummarizer:
    model_name = "mock-instruct-v1"

    async def summarize(self, transcript: TranscriptionResult) -> SummaryOutput:
        await asyncio.sleep(0.05)
        segs = transcript.segments
        if not segs:
            raise ValueError("Cannot summarize an empty transcript.")
        duration = max(s.end_seconds for s in segs)
        mid = round(duration / 2, 2)
        return SummaryOutput(
            summary=(
                "This video introduces ClipSense AI, demonstrating how asynchronous GPU processing "
                "turns raw video into a searchable, chaptered transcript with an AI summary."
            ),
            topics=["Video Intelligence", "GPU Processing", "Semantic Search"],
            chapters=[
                ChapterOutput(
                    title="Introduction to ClipSense",
                    summary="Overview of the platform and its asynchronous architecture.",
                    start_seconds=segs[0].start_seconds,
                    end_seconds=mid,
                ),
                ChapterOutput(
                    title="Transcript Navigation and Search",
                    summary="How timestamped transcripts and semantic search enable instant seeking.",
                    start_seconds=mid,
                    end_seconds=duration,
                ),
            ],
        )


class InstructSummarizer:
    """Calls an OpenAI-compatible instruct endpoint (vLLM / llama.cpp / TGI) with JSON schema."""

    def __init__(self, url: str, model_name: str, api_key: str | None = None) -> None:
        self.url = url
        self.model_name = model_name
        self.api_key = api_key

    def _build_prompt(self, transcript: TranscriptionResult) -> str:
        lines = [
            f"[{s.start_seconds:.2f} - {s.end_seconds:.2f}] {s.text}"
            for s in transcript.segments
        ]
        return (
            "You are a video intelligence assistant. Read the timestamped transcript below and "
            "produce a concise summary, 3-6 topic tags, and ordered chapters covering the full "
            "duration using timestamps from the transcript.\n\n"
            "TRANSCRIPT:\n" + "\n".join(lines)
        )

    @staticmethod
    def parse_json_content(content: str) -> SummaryOutput:
        text = content.strip()
        fenced = re.search(r"```(?:json)?\s*(\{.*\})\s*```", text, re.DOTALL)
        if fenced:
            text = fenced.group(1)
        else:
            start, end = text.find("{"), text.rfind("}")
            if start != -1 and end > start:
                text = text[start : end + 1]
        try:
            raw = json.loads(text)
        except json.JSONDecodeError as exc:
            raise ValueError("Instruct model returned invalid JSON.") from exc
        try:
            return SummaryOutput.model_validate(raw)
        except ValidationError as exc:
            raise ValueError(f"Instruct model output failed schema validation: {exc}") from exc

    async def summarize(self, transcript: TranscriptionResult) -> SummaryOutput:
        headers = {"Content-Type": "application/json"}
        if self.api_key:
            headers["Authorization"] = f"Bearer {self.api_key}"
        payload = {
            "model": self.model_name,
            "messages": [
                {"role": "system", "content": "Return only valid JSON matching the requested schema."},
                {"role": "user", "content": self._build_prompt(transcript)},
            ],
            "temperature": 0.2,
            "response_format": {"type": "json_object", "schema": SUMMARY_JSON_SCHEMA},
        }
        async with httpx.AsyncClient(timeout=180.0) as client:
            resp = await client.post(self.url, json=payload, headers=headers)
            if resp.status_code == 400:
                payload.pop("response_format", None)
                resp = await client.post(self.url, json=payload, headers=headers)
            resp.raise_for_status()
            content = resp.json()["choices"][0]["message"]["content"]
        return self.parse_json_content(content)


def build_summarizer(mode: str):
    settings = get_settings()
    if mode == "mock":
        return MockSummarizer()
    return InstructSummarizer(
        settings.summary_model_url, settings.summary_model_name, settings.summary_model_api_key
    )
