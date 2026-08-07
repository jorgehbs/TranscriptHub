"""
Pipeline V2 de transcrição.

Separa duas tarefas que hoje são pedidas ao mesmo modelo:

  1. Transcrever  -> gpt-transcribe, o modelo recomendado pela OpenAI para
     transcrição. Tem metade da taxa de erro do whisper-1 e, ao contrário do
     gpt-4o-transcribe-diarize, aceita contexto para orientar o vocabulário.
  2. Atribuir falante e resumir -> um único modelo de texto, sobre a
     transcrição inteira.

Por que isso melhora o resultado:

  - O gpt-4o-transcribe-diarize não é recomendado pela OpenAI para transcrição
    comum; ele é otimizado para separar falantes, não para acertar palavras.
  - Ele não aceita prompt de contexto, então nome de medicamento e dosagem
    viravam chute.
  - A diarização era feita por chunk, de forma independente. O "Falante 1" do
    minuto 5 não tinha relação com o do minuto 6; numa consulta de 20 minutos
    são ~40 rotulagens desconexas. Aqui a atribuição é feita uma vez, sobre o
    texto inteiro, com o contexto de toda a consulta.

O texto transcrito nunca é reescrito pelo modelo de texto. Ele recebe as falas
numeradas e devolve apenas o mapa índice -> falante, então a transcrição que vai
para o prontuário é byte a byte a que saiu do transcritor.

Tudo aqui só roda com TRANSCRIPTION_V2=true. Com a flag desligada o fluxo
original permanece intacto.
"""

import io
import json
import logging
import os
import re
from typing import Dict, List, Optional, Tuple

logger = logging.getLogger(__name__)

# ---------------------------------------------------------------------------
# Configuração
# ---------------------------------------------------------------------------

TRANSCRIPTION_MODEL = os.environ.get("TRANSCRIPTION_MODEL", "gpt-transcribe")
SUMMARY_MODEL = os.environ.get("SUMMARY_MODEL", "gpt-5.6-sol")

TRANSCRIPTION_CONTEXT = os.environ.get(
    "TRANSCRIPTION_CONTEXT",
    "Consulta médica em português do Brasil, entre médico e paciente. "
    "Podem aparecer nomes de medicamentos, dosagens, posologias, exames, "
    "diagnósticos, códigos CID e termos clínicos.",
)

# Vocabulário do consultório: lista de nomes que o transcritor deve reconhecer.
#
# É a defesa mais eficaz contra nome de remédio errado, porque age na origem.
# Sem isto, o modelo ouve um som e escolhe a palavra mais provável do português
# geral — e "losartana" perde para palavras comuns. Com o nome na lista, ele
# passa a ser candidato natural.
#
# A base abaixo cobre o que se ouve num consultório clínico brasileiro. Não
# pretende ser exaustiva: prioriza os nomes de uso frequente e os que o
# transcritor erra com mais facilidade por soarem como palavras comuns.
VOCABULARIO_BASE = (
    "dipirona, paracetamol, ibuprofeno, nimesulida, diclofenaco, cetoprofeno, "
    "omeprazol, pantoprazol, esomeprazol, ranitidina, domperidona, bromoprida, "
    "ondansetrona, dimenidrinato, simeticona, "
    "losartana, valsartana, enalapril, captopril, anlodipino, nifedipino, "
    "atenolol, propranolol, metoprolol, carvedilol, bisoprolol, "
    "hidroclorotiazida, clortalidona, furosemida, espironolactona, "
    "sinvastatina, atorvastatina, rosuvastatina, ezetimiba, fenofibrato, "
    "metformina, glibenclamida, gliclazida, empagliflozina, dapagliflozina, "
    "insulina NPH, insulina regular, levotiroxina, "
    "prednisona, prednisolona, dexametasona, hidrocortisona, "
    "amoxicilina, clavulanato, azitromicina, cefalexina, ceftriaxona, "
    "ciprofloxacino, levofloxacino, sulfametoxazol, trimetoprima, "
    "metronidazol, nitrofurantoína, fosfomicina, fluconazol, aciclovir, "
    "ivermectina, albendazol, "
    "loratadina, desloratadina, cetirizina, dexclorfeniramina, hidroxizina, "
    "salbutamol, fenoterol, ipratrópio, budesonida, formoterol, beclometasona, "
    "montelucaste, prednisolona, "
    "sertralina, fluoxetina, escitalopram, paroxetina, venlafaxina, "
    "bupropiona, amitriptilina, nortriptilina, trazodona, mirtazapina, "
    "clonazepam, alprazolam, diazepam, zolpidem, quetiapina, risperidona, "
    "olanzapina, lítio, ácido valproico, carbamazepina, lamotrigina, "
    "gabapentina, pregabalina, "
    "alopurinol, colchicina, varfarina, rivaroxabana, apixabana, clopidogrel, "
    "ácido acetilsalicílico, AAS, sildenafila, tadalafila, tansulosina, "
    "finasterida, dutasterida, "
    "ácido fólico, sulfato ferroso, vitamina D, colecalciferol, cianocobalamina, "
    "carbonato de cálcio, alendronato, "
    "hemograma, creatinina, ureia, TSH, T4 livre, glicemia de jejum, "
    "hemoglobina glicada, colesterol total, HDL, LDL, triglicerídeos, "
    "TGO, TGP, gama GT, PCR, VHS, EAS, urocultura, "
    "ultrassonografia, tomografia, ressonância magnética, eletrocardiograma, "
    "ecocardiograma, endoscopia, colonoscopia"
)

# O consultório pode acrescentar nomes próprios pela variável de ambiente. Eles
# somam à base, não a substituem — o histórico de prescrições do PrescHub é a
# fonte certa para essa lista, porque traz exatamente os nomes que aparecem nas
# consultas deste médico.
_VOCABULARIO_EXTRA = os.environ.get("TRANSCRIPTION_VOCABULARY", "").strip()
TRANSCRIPTION_VOCABULARY = (
    f"{VOCABULARIO_BASE}, {_VOCABULARIO_EXTRA}" if _VOCABULARIO_EXTRA else VOCABULARIO_BASE
)


def build_transcription_prompt() -> str:
    """Monta o contexto enviado ao transcritor, com o vocabulário se houver."""
    if not TRANSCRIPTION_VOCABULARY:
        return TRANSCRIPTION_CONTEXT

    return (
        f"{TRANSCRIPTION_CONTEXT} "
        f"Termos que podem aparecer: {TRANSCRIPTION_VOCABULARY}."
    )

# Teto da API de transcrição da OpenAI. Uma consulta de 20 minutos em opus dá
# cerca de 4 MB, e uma de uma hora cabe folgado — por isso a transcrição final
# pode ser feita numa chamada única, sem fatiar.
MAX_UPLOAD_BYTES = 25 * 1024 * 1024


def is_enabled() -> bool:
    """
    Indica se o pipeline V2 está ligado. Ligado por padrão.

    Para voltar ao fluxo antigo, defina TRANSCRIPTION_V2=false.
    """
    return os.environ.get("TRANSCRIPTION_V2", "true").strip().lower() != "false"


def preview_enabled() -> bool:
    """
    Indica se o preview ao vivo deve ser transcrito durante a consulta.

    Desligado por padrão, e a razão é técnica antes de ser de custo: com
    gravação contínua (timeslice), apenas o primeiro parcial carrega o cabeçalho
    do container. Os seguintes são continuação e não são arquivos de áudio
    válidos isoladamente — mandá-los sozinhos para a API falha.

    Ligado, o preview transcreve o buffer acumulado, que é sempre um arquivo
    válido. O custo é quadrático: numa consulta de 20 minutos com parciais de
    30 s, são ~40 transcrições de duração crescente em vez de uma só. Ligue
    apenas se a exibição do texto durante a consulta for necessária.
    """
    return os.environ.get("TRANSCRIPTION_V2_PREVIEW", "false").strip().lower() == "true"


# ---------------------------------------------------------------------------
# Retenção do áudio da sessão
# ---------------------------------------------------------------------------
#
# O fluxo antigo apagava cada chunk logo após transcrevê-lo, o que impedia
# qualquer passada única sobre a gravação inteira. Aqui o áudio é acumulado
# durante a sessão e descartado no finalize ou no delete.
#
# Isto depende do navegador enviar parciais de uma gravação contínua
# (MediaRecorder.start(timeslice)) em vez de arquivos independentes gerados por
# stop()/start(). Com timeslice, o primeiro parcial traz o cabeçalho do
# container e os seguintes são continuação, então a concatenação byte a byte
# produz um arquivo válido. Com stop()/start() cada parcial é um arquivo
# completo e a concatenação não funciona.

SESSION_AUDIO: Dict[str, bytearray] = {}


def append_audio(session_id: str, content: bytes) -> int:
    """Acumula um parcial de áudio na sessão. Devolve o total acumulado."""
    buffer = SESSION_AUDIO.setdefault(session_id, bytearray())
    buffer.extend(content)
    return len(buffer)


def get_audio(session_id: str) -> bytes:
    return bytes(SESSION_AUDIO.get(session_id, b""))


def discard_audio(session_id: str) -> None:
    SESSION_AUDIO.pop(session_id, None)


# ---------------------------------------------------------------------------
# Transcrição
# ---------------------------------------------------------------------------


def transcribe(openai_client, audio: bytes, filename: str = "audio.webm",
               language: str = "pt") -> str:
    """
    Transcreve um áudio e devolve texto corrido.

    Sem diarização: a atribuição de falante é feita depois, sobre o texto
    completo. Em troca, ganhamos o transcritor mais preciso da linha e a
    possibilidade de passar vocabulário clínico como contexto.
    """
    if not audio:
        return ""

    if len(audio) > MAX_UPLOAD_BYTES:
        raise ValueError(
            f"Áudio de {len(audio) / (1024 * 1024):.1f} MB excede o limite de "
            f"{MAX_UPLOAD_BYTES / (1024 * 1024):.0f} MB da API de transcrição"
        )

    stream = io.BytesIO(audio)
    stream.name = filename

    response = openai_client.audio.transcriptions.create(
        model=TRANSCRIPTION_MODEL,
        file=stream,
        language=language,
        prompt=build_transcription_prompt(),
    )

    text = getattr(response, "text", "") or ""
    logger.info(
        "V2: transcrição concluída — %d bytes de áudio, %d caracteres",
        len(audio), len(text),
    )
    return text.strip()


# ---------------------------------------------------------------------------
# Segmentação e atribuição de falante
# ---------------------------------------------------------------------------

_SENTENCE_BOUNDARY = re.compile(r"(?<=[.!?…])\s+")


def split_into_utterances(text: str) -> List[str]:
    """
    Quebra o texto corrido em falas numeráveis, por fronteira de frase.

    A quebra é determinística e feita aqui, não pelo modelo. O modelo recebe
    estas falas prontas e só diz de quem é cada uma — assim o texto que vai para
    o prontuário é exatamente o que saiu do transcritor.
    """
    if not text or not text.strip():
        return []

    parts = [p.strip() for p in _SENTENCE_BOUNDARY.split(text.strip())]
    return [p for p in parts if p]


ATTRIBUTION_INSTRUCTIONS = """Você recebe a transcrição de uma consulta médica em português do Brasil, já quebrada em falas numeradas.

Sua tarefa tem duas partes.

PARTE 1 — Atribuir falante.
Para cada fala, diga quem falou. Use exatamente um destes valores:
  "medico"      — quem conduz a consulta, pergunta, examina, orienta, prescreve
  "paciente"    — quem relata sintomas, responde, descreve queixas
  "terceiro"    — acompanhante, familiar ou outra pessoa presente
  "indefinido"  — quando não há como decidir pelo conteúdo

Use o contexto de toda a consulta, não apenas a fala isolada. Falas curtas como
"sim", "certo" ou "uhum" devem ser atribuídas pelo turno de conversa em volta.

Regra crítica: NÃO reescreva, corrija, resuma ou reordene as falas. Você devolve
apenas o índice e o falante. O texto original é preservado por quem chamou.

PARTE 2 — Resumo clínico.
Gere o resumo estruturado seguindo exatamente o formato especificado abaixo.

{summary_spec}

FORMATO DA SUA RESPOSTA
Responda com um único objeto JSON, sem cercas de código e sem texto em volta:

{{
  "falantes": [{{"i": 0, "f": "medico"}}, {{"i": 1, "f": "paciente"}}],
  "resumo": "<o resumo em markdown, seguindo o formato acima>"
}}

O array "falantes" deve conter uma entrada para cada fala recebida, na ordem."""


def attribute_and_summarize(
    openai_client,
    utterances: List[str],
    summary_spec: str,
) -> Tuple[List[str], str]:
    """
    Numa única chamada: atribui falante a cada fala e gera o resumo clínico.

    Devolve (lista de falantes na ordem das falas, resumo em markdown).

    Antes eram duas chamadas — uma de transcrição diarizada por chunk e outra de
    resumo. Aqui o modelo vê a consulta inteira de uma vez, o que é justamente o
    que faltava para a atribuição ficar consistente do começo ao fim.
    """
    if not utterances:
        return [], ""

    numbered = "\n".join(f"{i}: {text}" for i, text in enumerate(utterances))
    instructions = ATTRIBUTION_INSTRUCTIONS.format(summary_spec=summary_spec)

    response = openai_client.chat.completions.create(
        model=SUMMARY_MODEL,
        messages=[
            {
                "role": "system",
                "content": (
                    "Você é um assistente médico especializado em documentação "
                    "clínica. Responde sempre em JSON válido."
                ),
            },
            {
                "role": "user",
                "content": f"{instructions}\n\nFALAS:\n{numbered}",
            },
        ],
        response_format={"type": "json_object"},
    )

    content = response.choices[0].message.content or "{}"
    speakers, summary = _parse_attribution(content, len(utterances))

    logger.info(
        "V2: atribuição e resumo concluídos — %d falas, %d caracteres de resumo",
        len(utterances), len(summary),
    )
    return speakers, summary


_LINHA_MEDICAMENTO = re.compile(r"^\s*[-*•]\s*(.+)$", re.MULTILINE)
_PALAVRA = re.compile(r"[a-záàâãéêíóôõúüç]{4,}", re.IGNORECASE)


def auditar_medicamentos(transcript: str, resumo: str) -> List[str]:
    """
    Aponta medicamentos do resumo cujo nome não aparece na transcrição.

    Última rede antes do prontuário: se o modelo trocou "losartona" por
    "Losartana", ou acrescentou um remédio que ninguém citou, a palavra não vai
    estar no texto transcrito. Não corrige nada — apenas devolve o que não bate,
    para ser marcado e revisado por quem assina.
    """
    if not transcript or not resumo:
        return []

    # Isola a seção de medicações; fora dela, nomes podem aparecer em texto corrido
    secao = ""
    capturando = False
    for linha in resumo.split("\n"):
        if linha.strip().startswith("##"):
            capturando = "medica" in linha.lower()
            continue
        if capturando:
            secao += linha + "\n"

    if not secao.strip():
        return []

    transcript_normalizado = transcript.lower()
    suspeitos: List[str] = []

    for item in _LINHA_MEDICAMENTO.findall(secao):
        if "[não confirmado]" in item.lower():
            continue  # o modelo já sinalizou

        # A primeira palavra longa da linha costuma ser o nome do medicamento
        palavras = _PALAVRA.findall(item)
        if not palavras:
            continue

        nome = palavras[0].lower()
        if nome not in transcript_normalizado:
            suspeitos.append(item.strip())

    if suspeitos:
        logger.warning(
            "V2: %d medicamento(s) do resumo não aparecem na transcrição: %s",
            len(suspeitos), suspeitos,
        )

    return suspeitos


def _parse_attribution(content: str, expected: int) -> Tuple[List[str], str]:
    """
    Lê a resposta do modelo com tolerância a falha.

    Se o JSON vier quebrado ou incompleto, as falas sem atribuição viram
    "indefinido" em vez de derrubar a consulta inteira — a transcrição é o
    ativo, o rótulo é acessório.
    """
    speakers = ["indefinido"] * expected
    summary = ""

    try:
        data = json.loads(content)
    except json.JSONDecodeError:
        logger.warning("V2: resposta de atribuição não era JSON válido; seguindo sem falantes")
        return speakers, ""

    if not isinstance(data, dict):
        return speakers, ""

    summary = str(data.get("resumo") or "")

    valid = {"medico", "paciente", "terceiro", "indefinido"}
    for entry in data.get("falantes") or []:
        if not isinstance(entry, dict):
            continue
        index = entry.get("i")
        speaker = str(entry.get("f") or "").strip().lower()
        if isinstance(index, int) and 0 <= index < expected and speaker in valid:
            speakers[index] = speaker

    missing = sum(1 for s in speakers if s == "indefinido")
    if missing:
        logger.warning("V2: %d de %d falas ficaram sem atribuição", missing, expected)

    return speakers, summary
