"""Pydantic v2 request/response models (the API contract)."""
from __future__ import annotations

from typing import Any

from pydantic import BaseModel


class JobCreated(BaseModel):
    id: str
    status: str


class ExportInfo(BaseModel):
    filename: str
    exported_at: str
    size: int


class ChunkSummary(BaseModel):
    idx: int
    start_ms: int
    end_ms: int
    finished: bool
    changed: bool
    cue_count: int


class JobSummary(BaseModel):
    id: str
    name: str
    status: str  # processing|ready|error
    error: str | None = None
    created_at: str
    window_ms: int
    cue_count: int
    chunk_count: int
    finished_count: int
    changed_count: int  # number of chunks whose saved text differs from the ORIGINAL
    exported: bool


class JobDetail(JobSummary):
    srt_filename: str
    media_filename: str
    duration_ms: int | None = None
    timeline_ms: int | None = None
    audio_mime: str | None = None
    last_chunk_index: int
    warnings: list[str]
    chunks: list[ChunkSummary]
    exports: list[ExportInfo]


class Event(BaseModel):
    id: int
    type: str
    ts: str  # UTC ISO 8601
    chunk_idx: int | None = None
    payload: Any = None


class CueView(BaseModel):
    cue_index: int
    srt_number: int
    start_ms: int
    end_ms: int
    original_text: str
    current_text: str


class ChunkDetail(BaseModel):
    idx: int
    start_ms: int
    end_ms: int
    finished: bool
    changed: bool
    has_prev: bool
    has_next: bool
    cues: list[CueView]
    history: list[Event]


class SaveCueIn(BaseModel):
    cue_index: int
    text: str


class SaveChunkIn(BaseModel):
    cues: list[SaveCueIn]


class FinishIn(BaseModel):
    finished: bool


class FinishOut(BaseModel):
    finished: bool
    all_finished: bool


class PositionIn(BaseModel):
    chunk_index: int


class ExportCreated(BaseModel):
    filename: str
    exported_at: str
