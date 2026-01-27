# SWE Documentation - Audio Transcription & Diarization API

## Índice

1. [Visão Geral](#visão-geral)
2. [Arquitetura do Sistema](#arquitetura-do-sistema)
3. [Stack Tecnológico](#stack-tecnológico)
4. [Estrutura de Arquivos](#estrutura-de-arquivos)
5. [Backend - API FastAPI](#backend---api-fastapi)
6. [Frontend Web](#frontend-web)
7. [SDK JavaScript](#sdk-javascript)
8. [Modelos de Dados](#modelos-de-dados)
9. [Fluxo de Dados](#fluxo-de-dados)
10. [API Endpoints](#api-endpoints)
11. [Autenticação e Segurança](#autenticação-e-segurança)
12. [Prompt de Resumo Médico](#prompt-de-resumo-médico)
13. [Tratamento de Erros](#tratamento-de-erros)
14. [Configuração e Deploy](#configuração-e-deploy)
15. [Integrações Externas](#integrações-externas)

---

## Visão Geral

### O que é este sistema?

Este é um sistema completo de **transcrição de áudio em tempo real com identificação de falantes (diarização)** e **geração automática de resumos médicos estruturados**. Foi desenvolvido especificamente para consultas médicas, permitindo que médicos gravem conversas com pacientes e recebam documentação clínica formatada automaticamente.

### Funcionalidades Principais

1. **Gravação de Áudio em Tempo Real**: Captura áudio do microfone do navegador
2. **Transcrição com Diarização**: Identifica diferentes falantes (médico vs paciente)
3. **Processamento em Chunks**: Envia áudio a cada ~30 segundos para processamento contínuo
4. **Resumo Médico Automático**: Gera documento clínico estruturado usando GPT-4
5. **Picture-in-Picture (PiP)**: Mini janela flutuante ao sair da aba durante gravação
6. **Persistência Local**: Dados salvos no localStorage para proteção contra perda
7. **API Externa**: Permite integração por sites parceiros via SDK ou REST

### Casos de Uso

- Médicos documentando consultas em tempo real
- Clínicas integrando transcrição em seus sistemas próprios
- Telemedicina com registro automático de atendimentos

---

## Arquitetura do Sistema

```
┌─────────────────────────────────────────────────────────────────┐
│                        CLIENTE (Navegador)                       │
├─────────────────────────────────────────────────────────────────┤
│  ┌─────────────────┐  ┌─────────────────┐  ┌─────────────────┐ │
│  │  Frontend Web   │  │ ConsultaSDK.js  │  │   PiP Window    │ │
│  │  (index.html)   │  │ (Sites externos)│  │ (Mini janela)   │ │
│  └────────┬────────┘  └────────┬────────┘  └────────┬────────┘ │
│           │                    │                    │           │
│           └────────────────────┼────────────────────┘           │
│                                │                                 │
│                    ┌───────────▼───────────┐                    │
│                    │     MediaRecorder     │                    │
│                    │   (Captura de Áudio)  │                    │
│                    └───────────┬───────────┘                    │
└────────────────────────────────┼────────────────────────────────┘
                                 │ Chunks a cada 30s
                                 ▼
┌─────────────────────────────────────────────────────────────────┐
│                     SERVIDOR (FastAPI + Uvicorn)                 │
├─────────────────────────────────────────────────────────────────┤
│  ┌─────────────────────────────────────────────────────────────┐│
│  │                        main.py                               ││
│  ├─────────────────────────────────────────────────────────────┤│
│  │  ┌─────────────┐  ┌─────────────┐  ┌─────────────────────┐  ││
│  │  │ API Interna │  │ API Externa │  │  Autenticação       │  ││
│  │  │ /session/*  │  │ /external/* │  │  (Bearer Token)     │  ││
│  │  └──────┬──────┘  └──────┬──────┘  └─────────────────────┘  ││
│  │         │                │                                   ││
│  │         └────────┬───────┘                                   ││
│  │                  ▼                                           ││
│  │  ┌─────────────────────────────────────────────────────────┐││
│  │  │           Processamento de Audio                        │││
│  │  │  - transcribe_audio_chunk()                             │││
│  │  │  - convert_to_mp3() (fallback com ffmpeg)               │││
│  │  │  - add_segments_to_session() (deduplicação)             │││
│  │  └──────────────────────┬──────────────────────────────────┘││
│  │                         │                                    ││
│  │  ┌─────────────────────────────────────────────────────────┐││
│  │  │           Geração de Resumo Médico                      │││
│  │  │  - generate_medical_summary()                           │││
│  │  │  - format_segments_as_dialogue()                        │││
│  │  └─────────────────────────────────────────────────────────┘││
│  └─────────────────────────────────────────────────────────────┘│
│                                                                  │
│  ┌─────────────────────────────────────────────────────────────┐│
│  │              ARMAZENAMENTO EM MEMÓRIA                        ││
│  │  SESSIONS: Dict[str, SessionState]                           ││
│  │  PARTNERS: Dict[str, PartnerInfo]                            ││
│  │  EXTERNAL_SESSION_PARTNER: Dict[str, str]                    ││
│  └─────────────────────────────────────────────────────────────┘│
└─────────────────────────────────────────────────────────────────┘
                                 │
                                 ▼
┌─────────────────────────────────────────────────────────────────┐
│                        OPENAI APIs                               │
├─────────────────────────────────────────────────────────────────┤
│  ┌─────────────────────────┐  ┌─────────────────────────────┐   │
│  │ gpt-4o-transcribe-      │  │ gpt-4o                      │   │
│  │ diarize                 │  │ (Chat Completions)          │   │
│  │ (Audio Transcription)   │  │ (Medical Summary)           │   │
│  └─────────────────────────┘  └─────────────────────────────┘   │
└─────────────────────────────────────────────────────────────────┘
```

---

## Stack Tecnológico

### Backend

| Tecnologia | Versão | Propósito |
|------------|--------|-----------|
| Python | 3.11 | Linguagem principal |
| FastAPI | (ver requirements.txt) | Framework web assíncrono |
| Uvicorn | (ver requirements.txt) | Servidor ASGI para desenvolvimento |
| Gunicorn | (ver requirements.txt) | Servidor WSGI para produção |
| Pydantic | >=2.0 | Validação de dados e modelos |
| OpenAI SDK | (instalado via integração Replit) | Cliente para APIs da OpenAI |
| python-multipart | (ver requirements.txt) | Upload de arquivos multipart |

**Nota**: As versões exatas dependem do ambiente. O arquivo `requirements.txt` não pina versões específicas.

### Frontend

| Tecnologia | Propósito |
|------------|-----------|
| HTML5 | Estrutura da página |
| CSS3 | Estilos e animações |
| JavaScript (ES6+) | Lógica de gravação e comunicação |
| MediaRecorder API | Captura de áudio do microfone |
| Document PiP API | Picture-in-Picture |
| localStorage API | Persistência local de dados |
| Wake Lock API | Manter tela ativa durante gravação |

### APIs OpenAI Utilizadas

| API | Modelo | Propósito |
|-----|--------|-----------|
| Audio Transcriptions | gpt-4o-transcribe-diarize | Transcrição com identificação de falantes |
| Chat Completions | gpt-4o | Geração de resumo médico estruturado |

**Nota sobre o modelo de transcrição**: O modelo `gpt-4o-transcribe-diarize` com `response_format="diarized_json"` é utilizado para obter segmentos com identificação de falantes. Este é um recurso disponível na API de transcrições da OpenAI.

---

## Estrutura de Arquivos

```
projeto/
├── main.py                     # Aplicação FastAPI principal (1046 linhas)
├── models.py                   # Modelos Pydantic (101 linhas)
├── requirements.txt            # Dependências Python
├── replit.md                   # Documentação do projeto Replit
├── swe.md                      # Esta documentação técnica
├── INTEGRACAO_EXTERNA.md       # Guia de integração para parceiros
├── .replit                     # Configuração Replit
└── static/
    ├── index.html              # Frontend web (1573 linhas)
    └── sdk/
        └── consulta-sdk.js     # SDK JavaScript (492 linhas)
```

### Descrição dos Arquivos

#### `main.py` - Aplicação Principal

Contém toda a lógica do backend:
- Configuração do FastAPI e CORS
- Endpoints da API interna e externa
- Funções de transcrição de áudio
- Geração de resumo médico
- Gerenciamento de sessões
- Autenticação por API key

#### `models.py` - Modelos de Dados

Define todos os tipos Pydantic:
- `Segment`: Segmento de transcrição com falante e timestamps
- `SessionState`: Estado de uma sessão de gravação
- `PartnerInfo`: Informações de parceiro externo
- Request/Response models para cada endpoint

#### `static/index.html` - Frontend Web

Interface completa de gravação:
- Controles de início/parada
- Exibição de transcrição em tempo real
- Visualização de segmentos diarizados
- Resumo médico formatado
- Picture-in-Picture
- Exportação em Markdown

#### `static/sdk/consulta-sdk.js` - SDK para Parceiros

Biblioteca JavaScript para sites externos:
- Classe `ConsultaSDK` com API simples
- Gerenciamento automático de chunks
- Picture-in-Picture integrado
- Callbacks para eventos

---

## Backend - API FastAPI

### Inicialização da Aplicação

```python
app = FastAPI(
    title="Audio Transcription & Diarization API",
    description="Backend for real-time audio transcription with speaker diarization",
    version="1.0.0",
)

app.add_middleware(
    CORSMiddleware,
    allow_origins=["*"],           # Permite qualquer origem
    allow_credentials=True,
    allow_methods=["*"],
    allow_headers=["*"],
    expose_headers=["X-Session-ID"]
)
```

### Gerenciamento de Estado

O sistema usa três dicionários em memória:

```python
SESSIONS: Dict[str, SessionState] = {}        # Sessões ativas
PARTNERS: Dict[str, PartnerInfo] = {}         # Parceiros cadastrados
EXTERNAL_SESSION_PARTNER: Dict[str, str] = {} # Mapeamento sessão -> parceiro
```

**Importante**: Dados são perdidos ao reiniciar o servidor. Para produção com persistência, considere adicionar banco de dados.

### Transcrição de Áudio

A função `transcribe_audio_chunk()` é o coração do sistema:

```python
def transcribe_audio_chunk(audio_file_path: str, language: str = "pt", retry_count: int = 0) -> list:
    """
    Envia arquivo de áudio para API OpenAI com diarização.
    
    Fluxo:
    1. Tenta transcrever com modelo gpt-4o-transcribe-diarize
    2. Se falhar, converte para MP3 com ffmpeg e tenta novamente
    3. Extrai segmentos com speaker labels
    4. Retorna lista de segmentos
    """
```

#### Formato de Resposta da OpenAI

```python
{
    "duration": 30.5,
    "segments": [
        {
            "speaker": "A",
            "start": 0.0,
            "end": 5.2,
            "text": "Olá, como você está se sentindo hoje?"
        },
        {
            "speaker": "B", 
            "start": 5.5,
            "end": 12.3,
            "text": "Estou com dor de cabeça há três dias..."
        }
    ]
}
```

### Deduplicação de Segmentos

Como chunks têm sobreposição, segmentos duplicados são filtrados:

```python
DEDUP_TIME_THRESHOLD = 1.0  # segundos

def is_duplicate_segment(existing_segments: list, new_segment: Segment) -> bool:
    """
    Um segmento é duplicado se:
    - Texto idêntico AND
    - Diferença de start time < 1 segundo
    """
    for existing in existing_segments:
        if existing.text == new_segment.text:
            if abs(existing.start - new_segment.start) < DEDUP_TIME_THRESHOLD:
                return True
    return False
```

### Conversão de Timestamps

Chunks têm timestamps relativos (0-30s). São convertidos para timeline global:

```python
def add_segments_to_session(session, raw_segments, start_global_seconds):
    for raw_seg in raw_segments:
        global_start = start_global_seconds + raw_seg["start"]
        global_end = start_global_seconds + raw_seg["end"]
        # ... cria segmento com timestamps globais
```

---

## Frontend Web

### Arquitetura JavaScript

O frontend usa JavaScript vanilla com as seguintes variáveis de estado:

```javascript
let audioStream = null;          // Stream do microfone
let mediaRecorder = null;        // Instância do MediaRecorder
let sessionId = null;            // ID da sessão ativa
let chunkIndex = 0;              // Índice do chunk atual
let isRecording = false;         // Flag de gravação
let recordingStartTime = null;   // Timestamp de início
let pendingChunks = [];          // Fila de chunks pendentes
let currentTranscript = { plain_text: '', segments: [] };
let currentSummary = '';         // Resumo médico
let pipWindow = null;            // Referência à janela PiP
```

### Fluxo de Gravação

```javascript
async function startRecording() {
    // 1. Cria sessão no backend
    const response = await fetch('/session', { method: 'POST' });
    sessionId = (await response.json()).session_id;
    
    // 2. Solicita acesso ao microfone
    audioStream = await navigator.mediaDevices.getUserMedia({
        audio: {
            echoCancellation: true,
            noiseSuppression: true,
            autoGainControl: true,
            channelCount: 1,
            sampleRate: 16000
        }
    });
    
    // 3. Inicia MediaRecorder
    startNewChunkRecording();
    
    // 4. Configura timer e UI
    startTimer();
}
```

### Estratégia de Chunks

O sistema usa uma estratégia de **stop/start** em vez de `requestData()`:

```javascript
function startNewChunkRecording() {
    const currentChunkIndex = chunkIndex;
    const currentStartTime = Date.now() - recordingStartTime;
    chunkIndex++;
    
    mediaRecorder = new MediaRecorder(audioStream, {
        mimeType: 'audio/webm;codecs=opus'
    });
    
    let chunks = [];
    
    mediaRecorder.ondataavailable = (event) => {
        if (event.data.size > 0) chunks.push(event.data);
    };
    
    mediaRecorder.onstop = () => {
        const blob = new Blob(chunks, { type: 'audio/webm' });
        pendingChunks.push({
            blob, 
            index: currentChunkIndex,
            startGlobalSeconds: currentStartTime / 1000
        });
        processQueue();
    };
    
    mediaRecorder.start();
    
    // Para e reinicia após 30 segundos
    setTimeout(() => {
        if (isRecording && mediaRecorder.state === 'recording') {
            mediaRecorder.stop();
            startNewChunkRecording();
        }
    }, CHUNK_DURATION_MS);
}
```

### Picture-in-Picture (PiP)

O PiP usa a Document Picture-in-Picture API (Chrome/Edge 116+):

```javascript
async function openPictureInPicture() {
    if (!('documentPictureInPicture' in window)) return;
    
    pipWindow = await window.documentPictureInPicture.requestWindow({
        width: 320,
        height: 180
    });
    
    // Injeta HTML e CSS na janela PiP
    pipWindow.document.body.innerHTML = `
        <div class="pip-status">
            <div class="pip-recording-dot"></div>
            <span>Registrando...</span>
        </div>
        <div id="pipTimer" class="pip-timer">00:00</div>
        <button id="pipStopBtn" class="pip-btn">Encerrar</button>
    `;
    
    // Configura botão de parar
    pipWindow.document.getElementById('pipStopBtn').onclick = () => {
        closePictureInPicture();
        stopRecording();
    };
}
```

#### PiP Automático via Media Session

Para abrir PiP automaticamente ao mudar de aba:

```javascript
function initPictureInPicture() {
    if ('mediaSession' in navigator) {
        try {
            navigator.mediaSession.setActionHandler('enterpictureinpicture', async () => {
                if (isRecording && !pipWindow) {
                    await openPictureInPicture();
                }
            });
        } catch (error) {
            console.log('Media Session PiP not supported');
        }
    }
}
```

### Persistência Local

Dados são salvos no localStorage automaticamente:

```javascript
function saveToStorage() {
    const data = {
        transcript: currentTranscript,
        summary: currentSummary,
        sessionId: sessionId,
        timestamp: Date.now()
    };
    localStorage.setItem(STORAGE_KEY, JSON.stringify(data));
}

function restoreFromStorage() {
    const saved = localStorage.getItem(STORAGE_KEY);
    if (saved) {
        const data = JSON.parse(saved);
        // Restaura apenas se < 1 hora
        const hourAgo = Date.now() - (60 * 60 * 1000);
        if (data.timestamp > hourAgo) {
            currentTranscript = data.transcript;
            currentSummary = data.summary;
            // Atualiza UI...
        }
    }
}
```

---

## SDK JavaScript

### Classe ConsultaSDK

```javascript
class ConsultaSDK {
    constructor(options = {}) {
        // Obrigatório
        this.apiKey = options.apiKey;
        
        // Opcional
        this.baseUrl = options.baseUrl || this._detectBaseUrl();
        this.language = options.language || 'pt';
        
        // Callbacks
        this.onSummary = options.onSummary || (() => {});
        this.onError = options.onError || console.error;
        this.onStatusChange = options.onStatusChange || (() => {});
        this.onChunkProcessed = options.onChunkProcessed || (() => {});
        
        // Estado interno
        this.sessionId = null;
        this.isRecording = false;
        this.chunkIndex = 0;
        this.pendingChunks = [];
    }
    
    async start() {
        // Inicia gravação
        // Retorna true se sucesso
    }
    
    async stop() {
        // Para gravação, aguarda chunks pendentes
        // Solicita resumo médico
        // Retorna { summary, duration_seconds }
    }
    
    getStatus() {
        return {
            isRecording: this.isRecording,
            sessionId: this.sessionId,
            elapsedSeconds: this.elapsedSeconds,
            pendingChunks: this.pendingChunks.length,
            pipSupported: this.pipSupported,
            pipOpen: !!this.pipWindow
        };
    }
}
```

### Upload de Chunks (Base64)

O SDK usa o endpoint JSON com base64:

```javascript
async _blobToBase64(blob) {
    return new Promise((resolve, reject) => {
        const reader = new FileReader();
        reader.onloadend = () => {
            const base64 = reader.result.split(',')[1];
            resolve(base64);
        };
        reader.onerror = reject;
        reader.readAsDataURL(blob);
    });
}

async _processQueue() {
    while (this.pendingChunks.length > 0) {
        const chunk = this.pendingChunks[0];
        
        const audioBase64 = await this._blobToBase64(chunk.blob);
        
        await this._apiRequest(`/external/session/${this.sessionId}/chunk/json`, {
            method: 'POST',
            headers: { 'Content-Type': 'application/json' },
            body: JSON.stringify({
                audio_base64: audioBase64,
                chunk_index: chunk.index,
                start_global_seconds: chunk.startGlobalSeconds,
                filename: `chunk_${chunk.index}.webm`
            })
        });
        
        this.pendingChunks.shift();
    }
}
```

---

## Modelos de Dados

### Segment

```python
class Segment(BaseModel):
    """Um segmento transcrito com informações de falante e tempo."""
    speaker_label: str  # "A", "B", "C", etc.
    start: float        # Tempo de início em segundos (timeline global)
    end: float          # Tempo de fim em segundos
    text: str           # Texto transcrito
```

### SessionState

```python
class SessionState(BaseModel):
    """Estado de uma sessão de gravação armazenada em memória."""
    session_id: str
    created_at: datetime
    segments: List[Segment] = []
    last_chunk_index: int = -1
```

### PartnerInfo

```python
class PartnerInfo(BaseModel):
    """Configuração de parceiro para acesso à API externa."""
    name: str
    api_key_hash: str       # Hash SHA256 da API key
    allowed_origins: List[str] = ["*"]
    rate_limit: int = 100   # Requisições por hora
    created_at: datetime
```

### ExternalChunkJsonRequest

```python
class ExternalChunkJsonRequest(BaseModel):
    """Request body para upload de chunk via JSON."""
    audio_base64: str           # Áudio codificado em base64
    chunk_index: int            # Índice sequencial (0, 1, 2...)
    start_global_seconds: float # Tempo de início na timeline global
    filename: str = "audio.webm"
```

---

## Fluxo de Dados

### Fluxo Completo de uma Consulta

```
1. CRIAR SESSÃO
   Cliente → POST /session → Servidor
   Servidor cria SessionState vazia
   Retorna session_id

2. GRAVAR E ENVIAR CHUNKS (loop a cada 30s)
   Cliente captura áudio via MediaRecorder
   Cliente → POST /session/{id}/chunk → Servidor
   Servidor → OpenAI gpt-4o-transcribe-diarize
   OpenAI retorna segmentos diarizados
   Servidor deduplica e armazena
   Retorna contagem de segmentos

3. OBTER TRANSCRIÇÃO (opcional, em tempo real)
   Cliente → GET /session/{id}/transcript → Servidor
   Retorna plain_text + segments[]

4. GERAR RESUMO
   Cliente → POST /session/{id}/summary → Servidor
   Servidor formata diálogo
   Servidor → OpenAI gpt-4o (Chat)
   OpenAI gera resumo estruturado
   Retorna summary em Markdown

5. ENCERRAR
   Cliente → DELETE /session/{id} → Servidor
   Servidor remove dados da memória
```

### Fluxo para API Externa

```
1. CRIAR SESSÃO
   Parceiro → POST /external/session (com Bearer token)
   Servidor valida API key
   Cria sessão vinculada ao parceiro

2. ENVIAR CHUNKS
   Parceiro → POST /external/session/{id}/chunk/json
   Mesma lógica de transcrição

3. FINALIZAR
   Parceiro → POST /external/session/{id}/finalize
   Gera resumo médico
   Deleta sessão automaticamente
   Retorna { summary, duration_seconds }
```

---

## API Endpoints

### API Interna (Frontend Web)

| Método | Endpoint | Descrição |
|--------|----------|-----------|
| GET | `/` | Serve o frontend HTML |
| GET | `/health` | Health check simples |
| GET | `/api` | Informações da API |
| POST | `/session` | Cria nova sessão |
| POST | `/session/{id}/chunk` | Envia chunk de áudio (multipart) |
| GET | `/session/{id}/transcript` | Obtém transcrição atual |
| POST | `/session/{id}/summary` | Gera resumo médico |
| DELETE | `/session/{id}` | Deleta sessão |

### API Externa (Parceiros)

| Método | Endpoint | Descrição |
|--------|----------|-----------|
| POST | `/external/session` | Cria sessão externa |
| POST | `/external/session/{id}/chunk` | Envia chunk (multipart) |
| POST | `/external/session/{id}/chunk/json` | Envia chunk (JSON/base64) |
| POST | `/external/session/{id}/finalize` | Finaliza e retorna resumo |

### Detalhes dos Endpoints

#### POST /session

**Response:**
```json
{
    "session_id": "uuid-v4",
    "message": "session created"
}
```

#### POST /session/{id}/chunk

**Request (multipart/form-data):**
- `file`: Arquivo de áudio (webm, mp3, wav, etc.)
- `chunk_index`: Índice do chunk (int)
- `start_global_seconds`: Tempo de início (float)

**Response:**
```json
{
    "session_id": "uuid",
    "chunk_index": 0,
    "segments_added": 5,
    "segments_total": 5
}
```

#### POST /external/session/{id}/chunk/json

**Request (JSON):**
```json
{
    "audio_base64": "SGVsbG8gV29ybGQ=...",
    "chunk_index": 0,
    "start_global_seconds": 0.0,
    "filename": "chunk_0.webm"
}
```

**Response:**
```json
{
    "session_id": "uuid",
    "chunk_index": 0,
    "status": "processed",
    "segments_count": 5
}
```

#### POST /external/session/{id}/finalize

**Response:**
```json
{
    "session_id": "uuid",
    "status": "completed",
    "summary": "## Queixa e Duração:\nDor de cabeça, 3 dias...",
    "duration_seconds": 185.5
}
```

---

## Autenticação e Segurança

### API Key para Parceiros

Parceiros são configurados via variável de ambiente:

```bash
PARTNER_API_KEYS=clinica_abc:sk_live_abc123,hospital_xyz:sk_live_xyz789
```

#### Validação de API Key

```python
def validate_api_key(authorization: Optional[str] = Header(None)) -> PartnerInfo:
    if not authorization or not authorization.startswith("Bearer "):
        raise HTTPException(401, "Missing or invalid Authorization header")
    
    api_key = authorization[7:]
    key_hash = hashlib.sha256(api_key.encode()).hexdigest()
    
    if key_hash not in PARTNERS:
        raise HTTPException(401, "Invalid API key")
    
    return PARTNERS[key_hash]
```

**Importante**: API keys são armazenadas como hashes SHA256, não em texto plano.

### CORS

Atualmente configurado para permitir todas as origens:

```python
allow_origins=["*"]
```

Para produção, considere restringir:

```python
allow_origins=["https://clinica-abc.com", "https://hospital-xyz.com"]
```

### Limites de Arquivo

```python
MAX_FILE_SIZE_MB = 20
MAX_FILE_SIZE_BYTES = MAX_FILE_SIZE_MB * 1024 * 1024  # 20MB
```

---

## Prompt de Resumo Médico

### Prompt Completo

O prompt define o formato do documento médico gerado:

```python
MEDICAL_SUMMARY_PROMPT = """Você é um assistente médico especializado em documentação clínica. Analise o diálogo abaixo entre médico e paciente e gere um resumo estruturado de atendimento médico.

REGRAS IMPORTANTES:
1. Inclua APENAS as seções que tiverem informações explicitamente mencionadas no diálogo
2. OMITA COMPLETAMENTE qualquer seção que não tenha informações no diálogo
3. Use nomes de medicamentos reais e válidos em português
4. Para hipóteses diagnósticas, use códigos CID-10 válidos
5. Não adicione comentários, saudações ou explicações - apenas o documento solicitado

FORMATO DO DOCUMENTO:

## Queixa e Duração:
Queixa principal resumida em no máximo 3 palavras e duração dos sintomas.
SEMPRE inclua esta seção - se não houver menção explícita, infira a queixa principal
a partir do contexto da consulta.

## História da Doença Atual:
História detalhada da doença atual, incluindo sintomas, fatores de melhora e piora...

## Medicações em uso:
Medicações em uso, com nome, dosagem e posologias...

## História pregressa:
Histórico pessoal de doenças e comorbidades...

## História Vacinal:
Histórico de vacinas recebidas...

## História Familiar:
Histórico de doenças em familiares...

## História Social e Hábitos de Vida:
Informações sobre estado conjugal, profissão, hábitos...

## Exame físico:
Achados do exame físico...

## Resultado de Exames:
Resultados de exames complementares...

## Hipóteses Diagnósticas:
Diagnósticos usando código CID-10...

## Medicações Prescritas:
Medicações prescritas com nome, dosagem e posologia...

## Orientações:
Orientações dadas ao paciente...

## Exames Complementares:
Exames solicitados...

## Atestado:
Atestado médico com dias de afastamento...

## Encaminhamento:
Encaminhamentos a outros profissionais...

## Resumo:
Profissão/localização, queixa, hipóteses, exames resumidos, conduta resumida...

---

DIÁLOGO DA CONSULTA:

{dialogue}

---

Gere o documento seguindo o formato acima. OMITA seções sem informações."""
```

### Configuração da Chamada GPT-4

```python
def generate_medical_summary(dialogue: str) -> str:
    response = openai_client.chat.completions.create(
        model="gpt-4o",
        messages=[
            {
                "role": "system",
                "content": "Você é um assistente médico especializado..."
            },
            {
                "role": "user",
                "content": MEDICAL_SUMMARY_PROMPT.format(dialogue=dialogue)
            }
        ],
        temperature=0.3  # Baixa para respostas mais consistentes
        # Sem max_tokens - usa limite padrão do modelo (~16k)
    )
    
    return response.choices[0].message.content
```

---

## Tratamento de Erros

### Erros de Transcrição

Se a transcrição falhar, o sistema tenta converter para MP3:

```python
def transcribe_audio_chunk(audio_file_path, language="pt", retry_count=0):
    try:
        # Tenta transcrição direta
        response = client.audio.transcriptions.create(...)
    except Exception as e:
        if retry_count < MAX_RETRIES:
            # Converte para MP3 com ffmpeg
            converted_path = convert_to_mp3(audio_file_path)
            if converted_path:
                # Tenta novamente com arquivo convertido
                response = client.audio.transcriptions.create(...)
```

### Validação de Base64

```python
try:
    audio_data = base64.b64decode(request.audio_base64, validate=True)
except Exception as e:
    raise HTTPException(400, f"Invalid base64 audio data: {str(e)}")

if not audio_data:
    raise HTTPException(400, "Base64 decoded to empty audio data")
```

### Códigos de Erro HTTP

| Código | Situação |
|--------|----------|
| 400 | Dados inválidos (arquivo vazio, base64 inválido) |
| 401 | API key ausente ou inválida |
| 403 | Sessão não pertence ao parceiro |
| 404 | Sessão não encontrada |
| 413 | Arquivo muito grande (>20MB) |
| 500 | Erro interno (falha na transcrição/resumo) |
| 503 | OPENAI_API_KEY não configurada |

---

## Configuração e Deploy

### Variáveis de Ambiente

| Variável | Obrigatória | Descrição |
|----------|-------------|-----------|
| `OPENAI_API_KEY` | Sim | Chave da API OpenAI |
| `PARTNER_API_KEYS` | Não | Parceiros no formato `nome:chave,nome2:chave2` |
| `SESSION_SECRET` | Não | Para funcionalidades futuras |

### Desenvolvimento

```bash
python -m uvicorn main:app --host 0.0.0.0 --port 5000 --reload
```

### Produção

```bash
python -m gunicorn main:app \
    --bind 0.0.0.0:5000 \
    --worker-class uvicorn.workers.UvicornWorker \
    --timeout 120
```

**Timeout de 120 segundos**: Necessário porque a geração de resumo médico pode demorar com consultas longas.

### Deploy no Replit

O arquivo `.replit` configura:
- Workflow de desenvolvimento com uvicorn + reload
- Deploy com gunicorn (autoscale)
- Timeout de 120s para workers

---

## Integrações Externas

### Como Integrar (SDK)

```html
<script src="https://SEU_DOMINIO/static/sdk/consulta-sdk.js"></script>
<script>
const consulta = new ConsultaSDK({
    apiKey: 'sk_live_X7kP9mN2vQ4wR8tY3uZ6',
    
    onSummary: (resumo) => {
        console.log('Resumo:', resumo);
    },
    
    onError: (error) => {
        console.error('Erro:', error);
    },
    
    onStatusChange: (status, message) => {
        console.log(`${status}: ${message}`);
    }
});

// Iniciar gravação
await consulta.start();

// Parar e obter resumo
const resultado = await consulta.stop();
console.log(resultado.summary);
</script>
```

### Como Integrar (REST API Direta)

```javascript
// 1. Criar sessão
const session = await fetch('/external/session', {
    method: 'POST',
    headers: { 'Authorization': 'Bearer sk_live_XXX' }
}).then(r => r.json());

// 2. Enviar chunks (a cada 30s)
await fetch(`/external/session/${session.session_id}/chunk/json`, {
    method: 'POST',
    headers: {
        'Authorization': 'Bearer sk_live_XXX',
        'Content-Type': 'application/json'
    },
    body: JSON.stringify({
        audio_base64: base64Audio,
        chunk_index: 0,
        start_global_seconds: 0.0,
        filename: 'chunk.webm'
    })
});

// 3. Finalizar
const result = await fetch(`/external/session/${session.session_id}/finalize`, {
    method: 'POST',
    headers: { 'Authorization': 'Bearer sk_live_XXX' }
}).then(r => r.json());

console.log(result.summary);
```

---

## Considerações Finais

### Limitações Conhecidas

1. **Armazenamento em memória**: Dados são perdidos ao reiniciar
2. **Sem autenticação no frontend**: Qualquer um pode usar a interface web
3. **CORS permissivo**: Aceita qualquer origem

### Melhorias Futuras Sugeridas

1. Adicionar banco de dados PostgreSQL para persistência
2. Implementar autenticação de usuários no frontend
3. Adicionar rate limiting por IP/parceiro
4. Implementar WebSocket para atualizações em tempo real
5. Adicionar suporte a múltiplos idiomas
6. Implementar fila de processamento (Celery/Redis) para alta carga

### Contato

Para dúvidas técnicas sobre integração, consulte o arquivo `INTEGRACAO_EXTERNA.md`.
