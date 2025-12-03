# Audio Transcription & Diarization API

## Overview
Backend FastAPI para transcrição de áudio em tempo real com identificação de segmentos usando o modelo whisper-1 da OpenAI.

O sistema recebe chunks de áudio de uma conversa (a cada ~30 segundos), processa cada chunk pela API da OpenAI, e armazena os segmentos diarizados em memória. Suporta sobreposição entre chunks com deduplicação automática.

Inclui um frontend web para gravação e visualização em tempo real.

## Project Structure
```
.
├── main.py           # FastAPI application with all endpoints
├── models.py         # Pydantic models for API requests/responses
├── requirements.txt  # Python dependencies
├── static/
│   └── index.html    # Frontend web interface
└── replit.md         # This documentation file
```

## Frontend Features
- Interface simples com botões Iniciar/Encerrar gravação
- Captura de áudio do microfone usando MediaRecorder API
- Envio automático de chunks a cada 25 segundos (com 5s de sobreposição)
- Exibição da transcrição em tempo real
- Visualização detalhada dos segmentos com diarização (falantes)
- Wake Lock API para manter gravação ativa em segundo plano
- Retry automático para chunks que falharem

## API Endpoints

### POST /session
Create a new recording session.
- Returns: `{ session_id, message }`

### POST /session/{session_id}/chunk
Upload and process an audio chunk.
- Form data: `file` (audio), `chunk_index` (int), `start_global_seconds` (float)
- Returns: `{ session_id, chunk_index, segments_added, segments_total }`

### GET /session/{session_id}/transcript
Get the current transcript with diarization.
- Returns: `{ session_id, plain_text, segments[] }`

### DELETE /session/{session_id}
Delete a session and free memory.
- Returns: `{ session_id, message }`

### GET /health
Health check endpoint.
- Returns: `{ status, sessions_count }`

## Configuration

### Required Secrets
- `OPENAI_API_KEY` - OpenAI API key for audio transcription

## Technical Notes

### Chunk Processing
- Each chunk is ~30 seconds of audio
- Chunks are sent every 25 seconds (5 seconds overlap)
- Timestamps are converted from chunk-relative to global timeline
- Duplicate segments are detected and filtered (same text + start time < 1s)

### Supported Audio Formats
- WebM (from browser), MP3, WAV, M4A, and other formats supported by OpenAI

### Memory Storage
- Sessions are stored in-memory (dict)
- Data is lost on server restart
- Use DELETE endpoint to free resources

## Running the Server
```bash
uvicorn main:app --host 0.0.0.0 --port 5000 --reload
```

## Recent Changes
- 2025-12-03: **Major fix** - Refactored MediaRecorder to stop/restart every 30s instead of using requestData(), fixing corrupted WebM chunks
- 2025-12-03: Implemented queue-based chunk processing for reliable uploads during recording
- 2025-12-03: Fixed timestamp capture using closures to ensure correct chunk alignment
- 2025-12-03: Added audio conversion with ffmpeg for more reliable transcription (converts WebM to MP3 on failure)
- 2025-12-03: Added retry logic for failed chunks in backend and frontend
- 2025-12-03: Added Wake Lock API support to prevent browser from sleeping during recording
- 2025-12-03: Changed transcription model from gpt-4o-transcribe to whisper-1 (gpt-4o-transcribe doesn't support verbose_json format needed for segment timestamps)
- 2025-12-03: Added frontend web interface with real-time transcription
- 2025-12-03: Initial implementation with all core endpoints
