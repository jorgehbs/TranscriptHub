"""
FastAPI backend for real-time audio transcription and diarization.

This API receives audio chunks from a conversation, sends them to OpenAI's
gpt-4o-transcribe model, and stores the diarized segments in memory.
It handles overlapping chunks and deduplicates segments automatically.

Includes external API for partner site integration with API key authentication.
"""

import os
import uuid
import tempfile
import subprocess
import threading
import logging
import hashlib
import secrets
from datetime import datetime
from typing import Dict, Optional, List

from fastapi import FastAPI, File, Form, UploadFile, HTTPException, status, Depends, Header, Request
from fastapi.concurrency import run_in_threadpool
from fastapi.middleware.cors import CORSMiddleware
from fastapi.staticfiles import StaticFiles
from fastapi.responses import FileResponse, Response, JSONResponse
from openai import OpenAI

import base64

import pipeline_v2

from models import (
    Segment,
    SessionState,
    SessionCreateResponse,
    ChunkProcessResponse,
    TranscriptResponse,
    DeleteSessionResponse,
    SummaryResponse,
    ExternalSessionResponse,
    ExternalChunkResponse,
    ExternalFinalizeResponse,
    ExternalChunkJsonRequest,
    PartnerInfo,
)

logging.basicConfig(level=logging.INFO)
logger = logging.getLogger(__name__)

OPENAI_API_KEY = os.environ.get("OPENAI_API_KEY")

client = None

MAX_RETRIES = 3


def get_openai_client() -> OpenAI:
    """Get or create the OpenAI client, raising an error if API key is not set."""
    global client
    if client is None:
        api_key = os.environ.get("OPENAI_API_KEY")
        if not api_key:
            raise HTTPException(
                status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
                detail="OPENAI_API_KEY environment variable is not set. Please configure it in your Replit secrets."
            )
        client = OpenAI(api_key=api_key)
    return client

SESSIONS: Dict[str, SessionState] = {}

PARTNERS: Dict[str, PartnerInfo] = {}

EXTERNAL_SESSION_PARTNER: Dict[str, str] = {}

def init_partners():
    """Initialize partner configurations from environment variables."""
    partner_keys_env = os.environ.get("PARTNER_API_KEYS", "")
    if partner_keys_env:
        for entry in partner_keys_env.split(","):
            if ":" in entry:
                name, api_key = entry.split(":", 1)
                name = name.strip()
                api_key = api_key.strip()
                if name and api_key:
                    key_hash = hashlib.sha256(api_key.encode()).hexdigest()
                    PARTNERS[key_hash] = PartnerInfo(
                        name=name,
                        api_key_hash=key_hash,
                        allowed_origins=["*"],
                        rate_limit=100
                    )
                    logger.info(f"Partner '{name}' registered")


def validate_api_key(authorization: Optional[str] = Header(None)) -> PartnerInfo:
    """Validate API key from Authorization header."""
    if not authorization:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Missing Authorization header",
            headers={"WWW-Authenticate": "Bearer"}
        )
    
    if not authorization.startswith("Bearer "):
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Invalid Authorization header format. Use 'Bearer <api_key>'",
            headers={"WWW-Authenticate": "Bearer"}
        )
    
    api_key = authorization[7:]
    key_hash = hashlib.sha256(api_key.encode()).hexdigest()
    
    if key_hash not in PARTNERS:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Invalid API key",
            headers={"WWW-Authenticate": "Bearer"}
        )
    
    return PARTNERS[key_hash]


MAX_FILE_SIZE_MB = 20
MAX_FILE_SIZE_BYTES = MAX_FILE_SIZE_MB * 1024 * 1024

DEDUP_TIME_THRESHOLD = 1.0

app = FastAPI(
    title="Audio Transcription & Diarization API",
    description="Backend for real-time audio transcription with speaker diarization using OpenAI gpt-4o-transcribe",
    version="1.0.0",
)

app.add_middleware(
    CORSMiddleware,
    allow_origins=["*"],
    allow_credentials=True,
    allow_methods=["*"],
    allow_headers=["*"],
    expose_headers=["X-Session-ID"]
)


@app.on_event("startup")
async def startup_event():
    """Initialize partners on startup."""
    init_partners()
    logger.info("Application started")


@app.get("/health")
async def health_check():
    """Fast health check endpoint for deployment monitoring."""
    return {"status": "ok"}


def convert_to_mp3(input_path: str) -> Optional[str]:
    """
    Convert audio file to MP3 format using ffmpeg.
    
    Args:
        input_path: Path to the input audio file
    
    Returns:
        Path to the converted MP3 file, or None if conversion fails
    """
    output_path = input_path.rsplit('.', 1)[0] + '_converted.mp3'
    
    try:
        result = subprocess.run(
            [
                'ffmpeg', '-y', '-i', input_path,
                '-vn',
                '-acodec', 'libmp3lame',
                '-ar', '16000',
                '-ac', '1',
                '-b:a', '64k',
                output_path
            ],
            capture_output=True,
            timeout=30
        )
        
        if result.returncode == 0 and os.path.exists(output_path):
            file_size = os.path.getsize(output_path)
            if file_size > 0:
                logger.info(f"Audio converted successfully: {file_size} bytes")
                return output_path
            else:
                logger.warning("Converted file is empty")
                return None
        else:
            logger.warning(f"FFmpeg conversion failed: {result.stderr.decode()}")
            return None
    except subprocess.TimeoutExpired:
        logger.warning("FFmpeg conversion timed out")
        return None
    except Exception as e:
        logger.warning(f"Audio conversion error: {e}")
        return None


def transcribe_audio_chunk(audio_file_path: str, language: str = "pt", retry_count: int = 0) -> list:
    """
    Send an audio file to OpenAI's transcription API with diarization.
    Uses gpt-4o-transcribe-diarize model for speaker identification.
    Includes retry logic with audio conversion on failure.
    
    Args:
        audio_file_path: Path to the audio file
        language: Language code for transcription (default: Portuguese)
        retry_count: Current retry attempt
    
    Returns:
        List of segment dictionaries with speaker, start, end, and text
    """
    openai_client = get_openai_client()
    converted_path = None
    
    import json as json_module
    
    try:
        with open(audio_file_path, "rb") as f:
            response = openai_client.audio.transcriptions.create(
                model="gpt-4o-transcribe-diarize",
                file=f,
                response_format="diarized_json",
                language=language
            )
            transcript = response
    except Exception as e:
        error_msg = str(e)
        logger.warning(f"Transcription attempt {retry_count + 1} failed: {error_msg}")
        
        if retry_count < MAX_RETRIES:
            converted_path = convert_to_mp3(audio_file_path)
            if converted_path:
                try:
                    with open(converted_path, "rb") as f:
                        response = openai_client.audio.transcriptions.create(
                            model="gpt-4o-transcribe-diarize",
                            file=f,
                            response_format="diarized_json",
                            language=language
                        )
                        transcript = response
                    logger.info("Transcription succeeded with converted audio")
                except Exception as e2:
                    logger.error(f"Transcription failed even with converted audio: {e2}")
                    raise e2
                finally:
                    if converted_path and os.path.exists(converted_path):
                        os.unlink(converted_path)
            else:
                raise e
        else:
            raise e
    
    segments = []
    
    logger.info(f"Transcript response type: {type(transcript)}")
    logger.info(f"Transcript response: {transcript}")
    
    if hasattr(transcript, 'model_dump'):
        transcript_dict = transcript.model_dump()
    elif hasattr(transcript, 'dict'):
        transcript_dict = transcript.dict()
    elif isinstance(transcript, str):
        transcript_dict = json_module.loads(transcript)
    else:
        transcript_dict = transcript
    
    logger.info(f"Transcript dict: {transcript_dict}")
    
    if isinstance(transcript_dict, dict):
        if 'segments' in transcript_dict and transcript_dict['segments']:
            for seg in transcript_dict['segments']:
                speaker = seg.get('speaker', seg.get('speaker_label', 'A'))
                
                if isinstance(speaker, str) and speaker.startswith('Speaker '):
                    speaker = speaker.replace('Speaker ', '')
                
                segments.append({
                    "speaker": speaker,
                    "start": seg.get('start', 0.0),
                    "end": seg.get('end', 0.0),
                    "text": seg.get('text', '').strip()
                })
                logger.info(f"Segment: speaker={speaker}, start={seg.get('start', 0)}, text={seg.get('text', '')[:50]}...")
        elif 'text' in transcript_dict and transcript_dict['text']:
            segments.append({
                "speaker": "A",
                "start": 0.0,
                "end": 0.0,
                "text": transcript_dict['text'].strip()
            })
            logger.info(f"No segments found, using full text: {transcript_dict['text'][:100]}...")
    elif hasattr(transcript, 'text') and transcript.text:
        segments.append({
            "speaker": "A",
            "start": 0.0,
            "end": 0.0,
            "text": transcript.text.strip()
        })
        logger.info(f"Fallback - using transcript.text: {transcript.text[:100]}...")
    
    logger.info(f"Total segments extracted: {len(segments)}")
    
    return segments


def is_duplicate_segment(existing_segments: list, new_segment: Segment) -> bool:
    """
    Check if a segment is a duplicate based on text and start time proximity.
    
    A segment is considered duplicate if there's an existing segment with:
    - The same text AND
    - Start time difference less than DEDUP_TIME_THRESHOLD seconds
    
    Args:
        existing_segments: List of existing Segment objects
        new_segment: The new segment to check
    
    Returns:
        True if the segment is a duplicate, False otherwise
    """
    for existing in existing_segments:
        if existing.text == new_segment.text:
            if abs(existing.start - new_segment.start) < DEDUP_TIME_THRESHOLD:
                return True
    return False


def ingest_chunk(
    session: SessionState,
    content: bytes,
    tmp_path: str,
    filename: str,
    chunk_index: int,
    start_global_seconds: float,
) -> int:
    """
    Processa um parcial de áudio, no pipeline V2 ou no original.

    Compartilhado pelos três handlers de chunk (interno, externo multipart e
    externo JSON), que antes repetiam este bloco.
    """
    if pipeline_v2.is_enabled():
        # V2: o parcial só é acumulado. A transcrição acontece uma vez no
        # finalize, sobre a gravação inteira — é isso que elimina a fronteira de
        # chunk cortando palavra e permite atribuir falante com o contexto todo.
        total = pipeline_v2.append_audio(session.session_id, content)
        raw_segments = []

        # Adianta a transcrição enquanto a consulta acontece, para que o
        # finalize precise apenas do resumo. Roda em segundo plano: quem enviou
        # o áudio recebe a resposta na hora, sem esperar por isto.
        if pipeline_v2.incremental_ligado():
            threading.Thread(
                target=pipeline_v2.transcrever_o_que_deu,
                args=(get_openai_client(), session.session_id),
                daemon=True,
            ).start()

        if pipeline_v2.preview_enabled():
            # Transcreve o buffer acumulado, não o parcial isolado: com gravação
            # contínua só o primeiro parcial tem cabeçalho de container, então o
            # fragmento sozinho não é um arquivo válido.
            preview_text = pipeline_v2.transcribe(
                get_openai_client(),
                pipeline_v2.get_audio(session.session_id),
                filename=filename or "chunk.webm",
            )
            if preview_text:
                session.segments = [
                    Segment(speaker_label="indefinido", start=0.0, end=0.0, text=preview_text)
                ]

        logger.info(
            "V2: parcial %d acumulado na sessão %s (%d bytes no total)",
            chunk_index, session.session_id, total,
        )
    else:
        raw_segments = transcribe_audio_chunk(tmp_path, language="pt")

    segments_added = add_segments_to_session(
        session=session,
        raw_segments=raw_segments,
        start_global_seconds=start_global_seconds,
    )

    session.last_chunk_index = max(session.last_chunk_index, chunk_index)
    return segments_added


def run_v2_finalization(session: SessionState) -> str:
    """
    Passada final do pipeline V2 sobre a gravação inteira.

    Transcreve o áudio acumulado numa chamada única, quebra em falas, e numa
    segunda chamada atribui falante e gera o resumo. Substitui os segmentos de
    preview da sessão pelo resultado definitivo e devolve o resumo.

    Sem fronteira de chunk no meio de palavra e com a atribuição feita sobre o
    texto completo, em vez de ~40 rotulagens independentes.
    """
    openai_client = get_openai_client()
    audio = pipeline_v2.get_audio(session.session_id)

    if not audio:
        logger.warning("V2: sessão %s não tem áudio acumulado", session.session_id)
        return ""

    # Caminho rápido: as falas já foram atribuídas durante a consulta, então o
    # finalize só transcreve a cauda e faz UMA chamada de resumo — cujo tempo não
    # cresce com a duração. Devolve None quando não houve atribuição adiantada,
    # e aí caímos no caminho de sempre logo abaixo.
    pronto = pipeline_v2.finalizar_com_atribuicao_pronta(
        openai_client, session.session_id, MEDICAL_SUMMARY_PROMPT
    )
    if pronto is not None:
        utterances, speakers, summary, transcript = pronto
    else:
        # Caminho de sempre: transcreve o que faltou e atribui + resume a
        # consulta inteira numa chamada. Mais lento em consulta longa, mas é a
        # rede que garante o resultado quando o adiantamento não rodou.
        transcript = pipeline_v2.transcricao_completa(openai_client, session.session_id)
        utterances = pipeline_v2.split_into_utterances(transcript)
        if not utterances:
            return ""
        speakers, summary = pipeline_v2.attribute_and_summarize(
            openai_client, utterances, MEDICAL_SUMMARY_PROMPT
        )

    if not utterances:
        return ""

    # Marca medicamentos que o resumo cita mas que não aparecem na transcrição.
    # Não remove nada: quem assina o prontuário decide, mas decide sabendo.
    suspeitos = pipeline_v2.auditar_medicamentos(transcript, summary)
    if suspeitos:
        summary += (
            "\n\n---\n"
            "⚠️ **Revisar**: os itens abaixo aparecem no resumo mas não foram "
            "encontrados na transcrição. Confira antes de validar.\n"
            + "\n".join(f"- {s}" for s in suspeitos)
        )

    # Substitui o preview pelos segmentos definitivos. Os tempos ficam zerados:
    # o gpt-transcribe não devolve timestamps, e a timeline por fala não é usada
    # a jusante — o que segue para o prontuário é o texto atribuído e o resumo.
    session.segments = [
        Segment(speaker_label=speakers[i], start=0.0, end=0.0, text=text)
        for i, text in enumerate(utterances)
    ]

    pipeline_v2.discard_audio(session.session_id)
    return summary


def add_segments_to_session(
    session: SessionState,
    raw_segments: list,
    start_global_seconds: float
) -> int:
    """
    Add transcribed segments to a session, converting to global timestamps
    and applying deduplication.
    
    Args:
        session: The session state to update
        raw_segments: List of raw segment dicts from OpenAI
        start_global_seconds: The global start time for this chunk
    
    Returns:
        Number of segments actually added (after deduplication)
    """
    added_count = 0
    
    for raw_seg in raw_segments:
        global_start = start_global_seconds + raw_seg["start"]
        global_end = start_global_seconds + raw_seg["end"]
        
        new_segment = Segment(
            speaker_label=raw_seg.get("speaker", "A"),
            start=global_start,
            end=global_end,
            text=raw_seg["text"]
        )
        
        if not is_duplicate_segment(session.segments, new_segment):
            session.segments.append(new_segment)
            added_count += 1
    
    return added_count


@app.post(
    "/session",
    response_model=SessionCreateResponse,
    status_code=status.HTTP_201_CREATED,
    summary="Create a new recording session",
    description="Creates a new session for audio transcription. Returns a unique session ID."
)
async def create_session():
    """
    Create a new recording session.
    
    Generates a unique UUID for the session and initializes it in memory.
    """
    session_id = str(uuid.uuid4())
    
    session = SessionState(
        session_id=session_id,
        created_at=datetime.utcnow(),
        segments=[],
        last_chunk_index=-1
    )
    
    SESSIONS[session_id] = session
    
    return SessionCreateResponse(session_id=session_id, message="session created")


@app.post(
    "/session/{session_id}/chunk",
    response_model=ChunkProcessResponse,
    summary="Upload and process an audio chunk",
    description="Receives an audio chunk, transcribes it with diarization, and adds segments to the session."
)
async def process_chunk(
    session_id: str,
    file: UploadFile = File(..., description="Audio file (mp3, wav, m4a, etc.)"),
    chunk_index: int = Form(..., description="Sequential index of this chunk (0, 1, 2, ...)"),
    start_global_seconds: float = Form(..., description="Start time of this chunk in the global conversation timeline")
):
    """
    Process an audio chunk for a session.
    
    The chunk is sent to OpenAI for transcription with diarization.
    Segments are converted to global timestamps and deduplicated
    before being added to the session.
    """
    if session_id not in SESSIONS:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail=f"Session '{session_id}' not found"
        )
    
    session = SESSIONS[session_id]
    
    content = await file.read()
    file_size = len(content)
    
    if file_size > MAX_FILE_SIZE_BYTES:
        raise HTTPException(
            status_code=status.HTTP_413_REQUEST_ENTITY_TOO_LARGE,
            detail=f"File size exceeds maximum allowed ({MAX_FILE_SIZE_MB} MB)"
        )
    
    if file_size == 0:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Empty file received"
        )
    
    suffix = os.path.splitext(file.filename or ".mp3")[1]
    
    with tempfile.NamedTemporaryFile(delete=False, suffix=suffix) as tmp_file:
        tmp_file.write(content)
        tmp_path = tmp_file.name
    
    try:
        segments_added = await run_in_threadpool(
            ingest_chunk,
            session=session,
            content=content,
            tmp_path=tmp_path,
            filename=file.filename or "chunk.webm",
            chunk_index=chunk_index,
            start_global_seconds=start_global_seconds,
        )

    finally:
        if os.path.exists(tmp_path):
            os.unlink(tmp_path)

    return ChunkProcessResponse(
        session_id=session_id,
        chunk_index=chunk_index,
        segments_added=segments_added,
        segments_total=len(session.segments)
    )


@app.get(
    "/session/{session_id}/transcript",
    response_model=TranscriptResponse,
    summary="Get the current transcript",
    description="Returns the complete transcription with diarization for a session."
)
async def get_transcript(session_id: str):
    """
    Retrieve the current transcript for a session.
    
    Returns both a plain text version (segments concatenated in order)
    and the full list of segments with speaker labels and timestamps.
    """
    if session_id not in SESSIONS:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail=f"Session '{session_id}' not found"
        )
    
    session = SESSIONS[session_id]
    
    sorted_segments = sorted(session.segments, key=lambda s: s.start)
    
    plain_text = " ".join(seg.text for seg in sorted_segments)
    
    return TranscriptResponse(
        session_id=session_id,
        plain_text=plain_text,
        segments=sorted_segments
    )


MEDICAL_SUMMARY_PROMPT = """Você é um assistente médico especializado em documentação clínica. Analise o diálogo abaixo entre médico e paciente e gere um resumo estruturado de atendimento médico.

REGRAS IMPORTANTES:
1. Inclua APENAS as seções que tiverem informações explicitamente mencionadas no diálogo
2. OMITA COMPLETAMENTE qualquer seção que não tenha informações no diálogo - não mencione a seção de forma alguma
3. Não adicione comentários, saudações ou explicações - apenas o documento solicitado

DUAS SITUAÇÕES DIFERENTES — não confunda:

(a) O assunto NÃO foi tratado na consulta → omita a seção inteira.
(b) O assunto FOI tratado, mas o áudio está ruim ou o termo é ambíguo →
    REGISTRE assim mesmo, com o texto que aparece na transcrição e a marca
    `[não confirmado]`. NÃO omita.

Omitir o que foi dito é tão prejudicial quanto inventar o que não foi. A regra
de não inventar vale para os DETALHES (nome, dose, código), nunca como licença
para descartar um assunto que a consulta abordou.

COMPLETUDE: registre tudo que foi tratado. Este resumo substitui a memória da
consulta — o que não entrar aqui se perde. Na dúvida entre registrar com
ressalva e não registrar, registre com ressalva.

CONCISÃO — cada assunto aparece UMA vez:

Completude é sobre quantos assuntos entram, não sobre quantas vezes cada um é
repetido. Um prontuário que repete a mesma frase em três seções não é mais
completo: é mais difícil de ler, e quem assina precisa varrer texto redundante
para achar o que importa.

- Cada informação vai na seção MAIS ESPECÍFICA que a comporta, e só nela.
  Medicamento vai em "Medicações em uso" — a História da Doença Atual pode dizer
  que houve tentativa de tratamento sem repetir nome, dose e horário.
- A História da Doença Atual NÃO reescreve a Queixa. Ela acrescenta: evolução,
  fatores de melhora e piora, sintomas associados, o que já foi tentado.
- NÃO escreva frases sobre o que não foi informado. "Não foram mencionados
  exames" é ruído: a ausência já está dita pela seção que não existe.
- Sem preâmbulo e sem fecho. Nada de "o paciente relata que" repetido a cada
  frase, nem conclusões genéricas do tipo "recomenda-se acompanhamento".
- Frases curtas. Registro clínico, não redação.

FIDELIDADE NOS DETALHES:

Este documento vai para um prontuário. Um nome de medicamento inventado ou
"corrigido" para um parecido é mais perigoso do que uma lacuna assumida.

- Reproduza nome de medicamento, dose e posologia EXATAMENTE como aparecem na
  transcrição. Não normalize, não corrija grafia, não troque por um princípio
  ativo parecido, não complete uma marca a partir de um fragmento.
- Se a transcrição trouxer algo que não é um medicamento reconhecível, transcreva
  como está e marque: `[não confirmado]`. Exemplo: `losartona 50mg [não confirmado]`.
- Se a dose não foi dita, escreva `dose não informada`. Nunca preencha com a
  dose usual do medicamento.
- Nunca acrescente medicamento que não apareça na transcrição, ainda que seja o
  esperado para o diagnóstico.
- CID-10: informe o código apenas quando o diagnóstico estiver explícito na
  conversa E você tiver certeza do código. Na dúvida, escreva só o nome do
  diagnóstico, sem código. Um código errado no prontuário vale menos que nenhum.
- Diante de áudio truncado ou ambíguo, registre o que dá para aproveitar e marque
  `[não confirmado]`. Não descarte o item inteiro por causa de um detalhe duvidoso:
  "dor abdominal, medicação [não confirmado]" serve ao médico; o silêncio não.

FORMATO DO DOCUMENTO:

## Queixa e Duração:
Queixa principal do paciente resumida em no máximo 3 palavras e duração dos sintomas. SEMPRE inclua esta seção - se não houver menção explícita, infira a queixa principal a partir do contexto da consulta (sintomas descritos, motivo aparente da visita, ou tema central da conversa). Se a duração não for mencionada, indique apenas a queixa.
Formato: texto corrido

## História da Doença Atual:
Evolução do quadro: início, curso, fatores de melhora e piora, sintomas associados, o que já foi tentado e com que resultado, estado emocional se abordado. NÃO repita a queixa nem redescreva as medicações com nome e dose — remeta a elas ("sem melhora com o analgésico em uso"). Só o que acrescenta ao que a Queixa já disse. (somente se o assunto foi tratado na consulta)
Formato: texto corrido, no máximo 5 linhas

## Medicações em uso:
Medicações em uso, com nome, dosagem e posologias (somente se o assunto foi tratado na consulta)
Copie o nome exatamente como está na transcrição. Se não for um medicamento que
você reconheça com segurança, mantenha a grafia e acrescente `[não confirmado]`.
Inclua TODO medicamento citado na consulta, mesmo os já interrompidos ou usados
por conta própria para o sintoma atual, indicando a situação — "em uso",
"suspenso", "usou por 3 dias". Um remédio citado que não aparece nesta seção é
informação perdida, ainda que apareça no texto da história.
Formato: lista

## História pregressa:
Histórico pessoal de doenças e comorbidades, inclusive com base nas medicações em uso. 
Considerar diagnósticos e cirurgias passadas (histórico). 
Considerar diagnósticos ativos.
Incluir alergias, se presente.
(somente se o assunto foi tratado na consulta)
Formato: texto corrido

## História Vacinal:
Histórico de vacinas recebidas pelo paciente e/ou informações sobre vacinas faltantes (somente se o assunto foi tratado na consulta)
Formato: texto corrido

## História Familiar:
Histórico de doenças em familiares (somente se o assunto foi tratado na consulta)
Formato: texto corrido

## História Social e Hábitos de Vida:
Informações sobre estado conjugal, profissão, tipo de moradia, com quem reside, se tem acesso a infraestruturas de higiene, tipo de transporte que utiliza, questões financeiras (somente se o assunto foi tratado na consulta)
Informações sobre hábitos de vida do paciente: atividade física, alimentação, sono, uso de tabaco, álcool e outras drogas, hábitos urinários e de evacuações, entre outros (somente se o assunto foi tratado na consulta)
Formato: texto corrido

## Exame físico:
Descrever aqui os achados do exame físico, incluindo aparência, aspecto, estado geral, estado mental, alterações de pele e anexos, exames direcionados por sistema. Incluir dados antropométricos e sinais vitais. (somente se o assunto foi tratado na consulta)
Formato: texto corrido

## Resultado de Exames:
Inserir aqui todos os resultados de exames complementares, com data, nome do exame e valores. (somente se o assunto foi tratado na consulta)
Formato: lista

## Hipóteses Diagnósticas:
Diagnósticos confirmados e hipóteses diagnósticas, usando código CID-10, inclusive com base nas medicações em uso. Forma da resposta: código CID-10: descrição do código
Formato: lista

## Medicações Prescritas:
Medicações que foram prescritas, com nome, dosagem e posologia. (somente se o assunto foi tratado na consulta)
Formato: lista

## Orientações:
Orientações dadas ao paciente. (somente se o assunto foi tratado na consulta)
Formato: lista 

## Exames Complementares:
Exames complementares que foram solicitados para o paciente realizar. (somente se o assunto foi tratado na consulta)
Formato: lista

## Atestado:
Descrever aqui o atestado médico com número de dias de afastamento que foi prescrito ao paciente (somente se o assunto foi tratado na consulta)
Formato: texto corrido

## Encaminhamento:
Descrever aqui caso o paciente tenha sido de fato encaminhado a outro profissional, sinalizar aqui (somente se o assunto foi tratado na consulta)
Formato: texto corrido

## Resumo:
Uma linha para quem vai reabrir este prontuário meses depois: queixa em até 3 palavras, hipótese diagnóstica e conduta. Nada além disso. Se a consulta não chegou a diagnóstico nem conduta, OMITA esta seção inteira — não a use para narrar o que faltou.
Formato: uma frase, no máximo duas

---

DIÁLOGO DA CONSULTA:

{dialogue}

---

Gere o documento de atendimento médico seguindo o formato acima. Lembre-se: OMITA COMPLETAMENTE qualquer seção que não tenha informações explícitas no diálogo."""


def format_segments_as_dialogue(segments: list) -> str:
    """
    Format transcription segments as a dialogue with speaker labels.
    
    Args:
        segments: List of Segment objects sorted by start time
    
    Returns:
        Formatted dialogue string
    """
    if not segments:
        return ""
    
    sorted_segments = sorted(segments, key=lambda s: s.start)
    
    dialogue_lines = []
    for seg in sorted_segments:
        speaker = f"Falante {seg.speaker_label}"
        dialogue_lines.append(f"{speaker}: {seg.text}")
    
    return "\n".join(dialogue_lines)


def generate_medical_summary(dialogue: str) -> str:
    """
    Generate a structured medical summary from the dialogue using OpenAI GPT-4.
    
    Args:
        dialogue: Formatted dialogue between doctor and patient
    
    Returns:
        Structured medical summary in markdown format
    """
    openai_client = get_openai_client()
    
    prompt = MEDICAL_SUMMARY_PROMPT.format(dialogue=dialogue)
    
    response = openai_client.chat.completions.create(
        model="gpt-4o",
        messages=[
            {
                "role": "system",
                "content": "Você é um assistente médico especializado em documentação clínica. Gere documentos de atendimento médico estruturados e precisos."
            },
            {
                "role": "user",
                "content": prompt
            }
        ],
        temperature=0.3
    )
    
    content = response.choices[0].message.content
    return content if content else ""


@app.post(
    "/session/{session_id}/summary",
    response_model=SummaryResponse,
    summary="Generate medical summary",
    description="Generates a structured medical summary from the diarized transcription using GPT-4."
)
async def generate_summary(session_id: str):
    """
    Generate a structured medical summary from the session's transcription.
    
    Takes the diarized dialogue and sends it to GPT-4 to create a
    comprehensive medical document following the specified format.
    """
    if session_id not in SESSIONS:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail=f"Session '{session_id}' not found"
        )
    
    session = SESSIONS[session_id]
    
    if pipeline_v2.is_enabled():
        # V2: transcreve o áudio inteiro numa passada e resolve falantes +
        # resumo numa única chamada. Não depende dos segmentos de preview.
        #
        # run_in_threadpool: a finalização faz chamadas OpenAI síncronas que,
        # numa consulta longa, passam de 120 s. Rodando direto no endpoint
        # async elas congelam o event loop, o heartbeat do worker para de
        # chegar ao gunicorn e ele mata o processo (WORKER TIMEOUT) — levando
        # junto todas as sessões em memória. No threadpool o loop segue vivo.
        try:
            summary = await run_in_threadpool(run_v2_finalization, session)
        except Exception as e:
            logger.error(f"Error generating summary (V2): {e}")
            raise HTTPException(
                status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
                detail=f"Error generating summary: {str(e)}"
            )

        if not summary:
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail="No audio available for this session. Please record audio first."
            )

        return SummaryResponse(session_id=session_id, summary=summary)

    if not session.segments:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="No transcription segments available. Please record audio first."
        )

    dialogue = format_segments_as_dialogue(session.segments)

    logger.info(f"Generating medical summary for session {session_id}")
    logger.info(f"Dialogue length: {len(dialogue)} characters")

    try:
        # Threadpool pelo mesmo motivo do caminho V2: chamada OpenAI síncrona
        # não pode rodar sobre o event loop.
        summary = await run_in_threadpool(generate_medical_summary, dialogue)
        logger.info(f"Summary generated successfully: {len(summary)} characters")
    except Exception as e:
        logger.error(f"Error generating summary: {e}")
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail=f"Error generating summary: {str(e)}"
        )
    
    return SummaryResponse(
        session_id=session_id,
        summary=summary
    )


@app.delete(
    "/session/{session_id}",
    response_model=DeleteSessionResponse,
    summary="Delete a session",
    description="Removes a session and all its data from memory."
)
async def delete_session(session_id: str):
    """
    Delete a recording session.
    
    Removes all session data from memory to free up resources.
    """
    if session_id not in SESSIONS:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail=f"Session '{session_id}' not found"
        )
    
    del SESSIONS[session_id]
    pipeline_v2.discard_audio(session_id)

    return DeleteSessionResponse(session_id=session_id, message="session deleted")


@app.get(
    "/",
    summary="App Only",
    description="Feed restrito ao app.",
    include_in_schema=False
)
async def root():
    """Redireciona para info da API — frontend removido."""
    return JSONResponse(content={
        "service": "DocLink TranscriptHub",
        "message": "API de transcrição ativa. Acesse /api para documentação.",
        "docs": "/docs"
    })


@app.get(
    "/api",
    summary="API Information",
    description="Returns basic API information and links to documentation."
)
async def api_info():
    """API information endpoint."""
    return {
        "name": "Audio Transcription & Diarization API",
        "version": "1.0.0",
        "description": "Real-time audio transcription with speaker diarization using OpenAI gpt-4o-transcribe",
        "documentation": "/docs",
        "openapi": "/openapi.json",
        "endpoints": {
            "create_session": "POST /session",
            "process_chunk": "POST /session/{session_id}/chunk",
            "get_transcript": "GET /session/{session_id}/transcript",
            "delete_session": "DELETE /session/{session_id}",
            "health_check": "GET /health"
        },
        "external_api": {
            "description": "API for external partner sites",
            "endpoints": {
                "create_session": "POST /external/session",
                "process_chunk": "POST /external/session/{session_id}/chunk",
                "finalize": "POST /external/session/{session_id}/finalize"
            },
            "authentication": "Bearer token in Authorization header"
        }
    }


@app.post(
    "/external/session",
    response_model=ExternalSessionResponse,
    status_code=status.HTTP_201_CREATED,
    summary="[External API] Create a new session",
    description="Creates a new recording session for external partner sites. Requires API key authentication.",
    tags=["External API"]
)
async def external_create_session(partner: PartnerInfo = Depends(validate_api_key)):
    """
    Create a new recording session for external partners.
    
    Requires valid API key in Authorization header.
    """
    session_id = str(uuid.uuid4())
    
    session = SessionState(
        session_id=session_id,
        created_at=datetime.utcnow(),
        segments=[],
        last_chunk_index=-1
    )
    
    SESSIONS[session_id] = session
    EXTERNAL_SESSION_PARTNER[session_id] = partner.api_key_hash
    
    logger.info(f"External session created by partner '{partner.name}': {session_id}")
    
    return ExternalSessionResponse(session_id=session_id, status="created")


@app.post(
    "/external/session/{session_id}/chunk",
    response_model=ExternalChunkResponse,
    summary="[External API] Upload audio chunk",
    description="Upload and process an audio chunk for an external session.",
    tags=["External API"]
)
async def external_process_chunk(
    session_id: str,
    file: UploadFile = File(..., description="Audio file (webm, mp3, wav, etc.)"),
    chunk_index: int = Form(..., description="Sequential chunk index"),
    start_global_seconds: float = Form(..., description="Start time in global timeline"),
    partner: PartnerInfo = Depends(validate_api_key)
):
    """
    Process an audio chunk for an external session.
    
    Validates that the session belongs to the authenticated partner.
    """
    if session_id not in SESSIONS:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail=f"Session '{session_id}' not found"
        )
    
    if EXTERNAL_SESSION_PARTNER.get(session_id) != partner.api_key_hash:
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Session does not belong to this partner"
        )
    
    session = SESSIONS[session_id]
    
    content = await file.read()
    file_size = len(content)
    
    if file_size > MAX_FILE_SIZE_BYTES:
        raise HTTPException(
            status_code=status.HTTP_413_REQUEST_ENTITY_TOO_LARGE,
            detail=f"File size exceeds maximum allowed ({MAX_FILE_SIZE_MB} MB)"
        )
    
    if file_size == 0:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Empty file received"
        )
    
    suffix = os.path.splitext(file.filename or ".mp3")[1]
    
    with tempfile.NamedTemporaryFile(delete=False, suffix=suffix) as tmp_file:
        tmp_file.write(content)
        tmp_path = tmp_file.name
    
    try:
        segments_added = await run_in_threadpool(
            ingest_chunk,
            session=session,
            content=content,
            tmp_path=tmp_path,
            filename=file.filename or "chunk.webm",
            chunk_index=chunk_index,
            start_global_seconds=start_global_seconds,
        )

        logger.info(f"External chunk {chunk_index} processed for session {session_id}: {segments_added} segments added")

    finally:
        if os.path.exists(tmp_path):
            os.unlink(tmp_path)

    return ExternalChunkResponse(
        session_id=session_id,
        chunk_index=chunk_index,
        status="processed",
        segments_count=len(session.segments)
    )


@app.post(
    "/external/session/{session_id}/chunk/json",
    response_model=ExternalChunkResponse,
    summary="[External API] Upload audio chunk (JSON/Base64)",
    description="Upload and process an audio chunk using JSON with base64-encoded audio. Alternative to multipart/form-data.",
    tags=["External API"]
)
async def external_process_chunk_json(
    session_id: str,
    request: ExternalChunkJsonRequest,
    partner: PartnerInfo = Depends(validate_api_key)
):
    """
    Process an audio chunk using JSON with base64-encoded audio.
    
    This is an alternative to the multipart/form-data endpoint that may be easier
    to integrate in some environments.
    
    Request body:
    - audio_base64: Base64 encoded audio data
    - chunk_index: Sequential chunk index (0, 1, 2, ...)
    - start_global_seconds: Start time in the global timeline
    - filename: Optional filename with extension (default: audio.webm)
    """
    if session_id not in SESSIONS:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail=f"Session '{session_id}' not found"
        )
    
    if EXTERNAL_SESSION_PARTNER.get(session_id) != partner.api_key_hash:
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Session does not belong to this partner"
        )
    
    session = SESSIONS[session_id]
    
    try:
        audio_data = base64.b64decode(request.audio_base64, validate=True)
    except Exception as e:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail=f"Invalid base64 audio data: {str(e)}"
        )
    
    if not audio_data:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Base64 decoded to empty audio data"
        )
    
    file_size = len(audio_data)
    
    if file_size > MAX_FILE_SIZE_BYTES:
        raise HTTPException(
            status_code=status.HTTP_413_REQUEST_ENTITY_TOO_LARGE,
            detail=f"File size exceeds maximum allowed ({MAX_FILE_SIZE_MB} MB)"
        )
    
    if file_size == 0:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Empty audio data received"
        )
    
    suffix = os.path.splitext(request.filename or ".webm")[1]
    
    with tempfile.NamedTemporaryFile(delete=False, suffix=suffix) as tmp_file:
        tmp_file.write(audio_data)
        tmp_path = tmp_file.name
    
    try:
        segments_added = await run_in_threadpool(
            ingest_chunk,
            session=session,
            content=audio_data,
            tmp_path=tmp_path,
            filename=request.filename or "chunk.webm",
            chunk_index=request.chunk_index,
            start_global_seconds=request.start_global_seconds,
        )

        logger.info(f"External chunk (JSON) {request.chunk_index} processed for session {session_id}: {segments_added} segments added")

    finally:
        if os.path.exists(tmp_path):
            os.unlink(tmp_path)
    
    return ExternalChunkResponse(
        session_id=session_id,
        chunk_index=request.chunk_index,
        status="processed",
        segments_count=len(session.segments)
    )


@app.post(
    "/external/session/{session_id}/finalize",
    response_model=ExternalFinalizeResponse,
    summary="[External API] Finalize session and get summary",
    description="Ends the session, generates the medical summary, and returns only the summary.",
    tags=["External API"]
)
async def external_finalize_session(
    session_id: str,
    partner: PartnerInfo = Depends(validate_api_key)
):
    """
    Finalize an external session and return the medical summary.
    
    This endpoint:
    1. Validates the session belongs to the partner
    2. Generates the medical summary using GPT-4
    3. Returns only the summary (not the raw transcript)
    4. Deletes the session data to free resources
    """
    if session_id not in SESSIONS:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail=f"Session '{session_id}' not found"
        )
    
    if EXTERNAL_SESSION_PARTNER.get(session_id) != partner.api_key_hash:
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Session does not belong to this partner"
        )
    
    session = SESSIONS[session_id]
    
    sorted_segments = sorted(session.segments, key=lambda s: s.start)
    duration_seconds = sorted_segments[-1].end if sorted_segments else 0.0

    logger.info(f"Generating medical summary for external session {session_id}")

    try:
        if pipeline_v2.is_enabled():
            # Threadpool: a finalização V2 retranscreve o áudio inteiro e gera
            # o resumo — em consulta longa isso passa dos 120 s do gunicorn.
            # Bloqueando o event loop, o heartbeat some e o worker é morto no
            # meio da requisição (WORKER TIMEOUT), perdendo todas as sessões.
            summary = await run_in_threadpool(run_v2_finalization, session)
            if not summary:
                raise HTTPException(
                    status_code=status.HTTP_400_BAD_REQUEST,
                    detail="No audio available for this session. Please record audio first."
                )
        else:
            if not session.segments:
                raise HTTPException(
                    status_code=status.HTTP_400_BAD_REQUEST,
                    detail="No transcription segments available. Please record audio first."
                )
            dialogue = format_segments_as_dialogue(session.segments)
            summary = await run_in_threadpool(generate_medical_summary, dialogue)

        logger.info(f"External summary generated: {len(summary)} characters")
    except HTTPException:
        raise
    except Exception as e:
        logger.error(f"Error generating summary: {e}")
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail=f"Error generating summary: {str(e)}"
        )

    del SESSIONS[session_id]
    pipeline_v2.discard_audio(session_id)
    if session_id in EXTERNAL_SESSION_PARTNER:
        del EXTERNAL_SESSION_PARTNER[session_id]
    
    logger.info(f"External session {session_id} finalized by partner '{partner.name}'")
    
    return ExternalFinalizeResponse(
        session_id=session_id,
        status="completed",
        summary=summary,
        duration_seconds=duration_seconds
    )


# Montar só o SDK (não expor index.html)
app.mount("/static/sdk", StaticFiles(directory="static/sdk"), name="static-sdk")


if __name__ == "__main__":
    import uvicorn
    uvicorn.run(app, host="0.0.0.0", port=5000)
