"""
Pydantic models for the audio transcription and diarization API.
"""

from datetime import datetime
from typing import List, Optional, Dict
from pydantic import BaseModel, Field


class Segment(BaseModel):
    """A single transcribed segment with speaker and timing information."""
    speaker_label: str = Field(..., description="Speaker identifier (e.g., 'A', 'B', 'C')")
    start: float = Field(..., description="Start time in seconds (global timeline)")
    end: float = Field(..., description="End time in seconds (global timeline)")
    text: str = Field(..., description="Transcribed text for this segment")


class SessionState(BaseModel):
    """State of a recording session stored in memory."""
    session_id: str = Field(..., description="Unique session identifier (UUID)")
    created_at: datetime = Field(default_factory=datetime.utcnow, description="Session creation timestamp")
    segments: List[Segment] = Field(default_factory=list, description="List of transcribed segments")
    last_chunk_index: int = Field(default=-1, description="Index of the last processed chunk")


class SessionCreateResponse(BaseModel):
    """Response when creating a new session."""
    session_id: str = Field(..., description="The unique session identifier")
    message: str = Field(default="session created", description="Status message")


class ChunkProcessResponse(BaseModel):
    """Response after processing an audio chunk."""
    session_id: str = Field(..., description="The session identifier")
    chunk_index: int = Field(..., description="Index of the processed chunk")
    segments_added: int = Field(..., description="Number of new segments added")
    segments_total: int = Field(..., description="Total segments in the session")


class TranscriptResponse(BaseModel):
    """Response containing the full transcript."""
    session_id: str = Field(..., description="The session identifier")
    plain_text: str = Field(..., description="Complete transcription as plain text")
    segments: List[Segment] = Field(..., description="List of segments with diarization")


class DeleteSessionResponse(BaseModel):
    """Response when deleting a session."""
    session_id: str = Field(..., description="The deleted session identifier")
    message: str = Field(default="session deleted", description="Status message")


class ErrorResponse(BaseModel):
    """Error response model."""
    detail: str = Field(..., description="Error description")


class SummaryResponse(BaseModel):
    """Response containing the medical summary."""
    session_id: str = Field(..., description="The session identifier")
    summary: str = Field(..., description="Structured medical summary in markdown format")


class PartnerInfo(BaseModel):
    """Partner configuration for external API access."""
    name: str = Field(..., description="Partner name")
    api_key_hash: str = Field(..., description="Hashed API key for validation")
    allowed_origins: List[str] = Field(default_factory=list, description="Allowed CORS origins for this partner")
    rate_limit: int = Field(default=100, description="Rate limit per hour")
    created_at: datetime = Field(default_factory=datetime.utcnow, description="Partner creation timestamp")


class ExternalSessionResponse(BaseModel):
    """Response for external API session creation."""
    session_id: str = Field(..., description="The unique session identifier")
    status: str = Field(default="created", description="Session status")


class ExternalChunkResponse(BaseModel):
    """Response for external API chunk processing."""
    session_id: str = Field(..., description="The session identifier")
    chunk_index: int = Field(..., description="Index of the processed chunk")
    status: str = Field(default="processed", description="Processing status")
    segments_count: int = Field(..., description="Total segments in the session")


class ExternalFinalizeResponse(BaseModel):
    """Response for external API session finalization - returns only the summary."""
    session_id: str = Field(..., description="The session identifier")
    status: str = Field(default="completed", description="Session status")
    summary: str = Field(..., description="Structured medical summary in markdown format")
    duration_seconds: float = Field(..., description="Total recording duration in seconds")


class ExternalChunkJsonRequest(BaseModel):
    """Request body for JSON-based chunk upload (alternative to multipart)."""
    audio_base64: str = Field(..., description="Base64 encoded audio data")
    chunk_index: int = Field(..., description="Sequential chunk index (0, 1, 2, ...)")
    start_global_seconds: float = Field(..., description="Start time in the global timeline (seconds)")
    filename: Optional[str] = Field(default="audio.webm", description="Original filename with extension")
