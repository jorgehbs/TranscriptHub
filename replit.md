# Audio Transcription & Diarization API

## Overview
Backend FastAPI para transcrição de áudio em tempo real com identificação de falantes usando o modelo gpt-4o-transcribe-diarize da OpenAI.

O sistema recebe chunks de áudio de uma conversa (a cada ~30 segundos), processa cada chunk pela API da OpenAI, e armazena os segmentos diarizados em memória. Suporta sobreposição entre chunks com deduplicação automática.

Inclui um frontend web robusto para gravação e visualização em tempo real com proteção contra perda de dados.

## Project Structure
```
.
├── main.py           # FastAPI application with all endpoints
├── models.py         # Pydantic models for API requests/responses
├── requirements.txt  # Python dependencies
├── static/
│   └── index.html    # Frontend web interface with reliability features
└── replit.md         # This documentation file
```

## Frontend Features
- Interface simples com botões Iniciar/Encerrar gravação
- Captura de áudio do microfone usando MediaRecorder API
- Envio automático de chunks a cada 30 segundos
- Exibição da transcrição em tempo real com cores por falante
- Visualização detalhada dos segmentos com diarização (Falante A, B, etc.)
- Wake Lock API para manter gravação ativa em segundo plano
- Retry automático para chunks que falharem
- **Recuperação automática do microfone** se houver desconexão
- **Persistência local** - transcrição salva no localStorage automaticamente
- **Restauração de dados** ao recarregar a página (dados das últimas 1h)
- **Exportar transcrição** como arquivo Markdown
- **Indicadores visuais** de status, erro e recuperação
- **Picture-in-Picture (Mini Janela)** - janela flutuante que aparece ao sair da aba durante gravação
  - Mostra timer e botão para encerrar
  - Abre automaticamente ao mudar de aba/minimizar (via Media Session API)
  - Pode ser aberta manualmente pelo botão "Mini Janela"
  - Suportado no Chrome 116+ e Edge 116+
  - Usa Media Session API para abertura automática sem interação do usuário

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

### POST /session/{session_id}/summary
Generate structured medical summary from the diarized transcript.
- Uses GPT-4 to analyze the dialogue and create a medical document
- Returns: `{ session_id, summary }` (markdown format)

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

## External API Integration

The system supports external site integration via SDK or REST API:

### SDK Usage
```javascript
const consulta = new ConsultaSDK({
    apiKey: 'YOUR_API_KEY',
    onSummary: (summary) => { /* handle summary */ }
});

await consulta.start();  // Start recording
await consulta.stop();   // Stop and get summary
```

### REST Endpoints
- `POST /external/session` - Create session
- `POST /external/session/{id}/chunk` - Upload audio chunk (multipart/form-data)
- `POST /external/session/{id}/chunk/json` - Upload audio chunk (JSON/base64) - **Recommended**
- `POST /external/session/{id}/finalize` - Get medical summary

### JSON Chunk Upload (Recommended)
```javascript
await fetch(`/external/session/${sessionId}/chunk/json`, {
    method: 'POST',
    headers: {
        'Authorization': 'Bearer API_KEY',
        'Content-Type': 'application/json'
    },
    body: JSON.stringify({
        audio_base64: 'base64-encoded-audio',
        chunk_index: 0,
        start_global_seconds: 0.0,
        filename: 'audio.webm'
    })
});
```

### Partner Configuration
Set `PARTNER_API_KEYS` env var: `partner_name:api_key,partner2:key2`

See `INTEGRACAO_EXTERNA.md` for full documentation.

## Recent Changes
- 2025-12-03: **External API** - Added /external/* endpoints for partner site integration with API key authentication
- 2025-12-03: **JavaScript SDK** - Created ConsultaSDK for easy external integration with PiP support
- 2025-12-03: **Picture-in-Picture** - Added floating mini window that appears when switching tabs during recording (Chrome/Edge 116+)
- 2025-12-03: PiP shows timer and stop button, auto-opens on tab change, can be opened manually
- 2025-12-03: **Medical Summary** - Added automatic medical summary generation using GPT-4 after transcription
- 2025-12-03: Summary follows structured medical format (queixa, história, medicações, diagnósticos, etc.)
- 2025-12-03: Summary is saved to localStorage and included in exported markdown
- 2025-12-03: **Critical fix** - Fixed recursive bug in checkRecorderHealth/startNewChunkRecording that caused recording deadlock
- 2025-12-03: Added needsRecovery flag to prevent recovery loop conflicts
- 2025-12-03: Fixed health check interval tracking - now properly cleared on stop to prevent timer leaks
- 2025-12-03: **Diarization** - Changed to gpt-4o-transcribe-diarize model for real speaker identification (Speaker A, B, etc.)
- 2025-12-03: **Major fix** - Refactored MediaRecorder to stop/restart every 30s instead of using requestData(), fixing corrupted WebM chunks
- 2025-12-03: Implemented queue-based chunk processing for reliable uploads during recording
- 2025-12-03: Fixed timestamp capture using closures to ensure correct chunk alignment
- 2025-12-03: Added audio conversion with ffmpeg for more reliable transcription (converts WebM to MP3 on failure)
- 2025-12-03: Added retry logic for failed chunks in backend and frontend
- 2025-12-03: Added Wake Lock API support to prevent browser from sleeping during recording
- 2025-12-03: Added frontend web interface with real-time transcription
- 2025-12-03: Initial implementation with all core endpoints
