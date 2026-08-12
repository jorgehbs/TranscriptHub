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
import subprocess
import tempfile
import threading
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
    SESSION_TEXTO.pop(session_id, None)
    SESSION_SEGUNDOS_OK.pop(session_id, None)
    SESSION_FALAS.pop(session_id, None)
    _LOCKS.pop(session_id, None)


# ---------------------------------------------------------------------------
# Transcrição durante a consulta
#
# O problema que isto resolve: transcrever tudo no finalize significava esperar
# ~0,15 s por segundo gravado. Numa consulta de 30 minutos, quase 5 minutos de
# espera depois de apertar o botão — com o médico e o paciente parados.
#
# A ideia: transcrever enquanto a consulta acontece, para que no fim reste
# apenas o resumo (~18 s, independente da duração).
#
# O obstáculo: os parciais que o navegador envia não são arquivos de áudio
# válidos isoladamente. Com MediaRecorder.start(timeslice), só o primeiro traz o
# cabeçalho do container; os seguintes são continuação. Mandar um deles sozinho
# para a API falha.
#
# A saída: o BUFFER ACUMULADO é sempre um arquivo válido. Então recortamos dele
# a faixa ainda não transcrita, com ffmpeg, e mandamos esse recorte.
#
# E o recorte é feito SEMPRE EM SILÊNCIO, nunca num instante arbitrário. Cortar
# no meio de uma palavra produziria duas metades que o transcritor tentaria
# adivinhar — "hidroclorotiazida" viraria "hidro" + "clorotiazida", ou coisa
# pior. Se não houver silêncio na janela, não cortamos: o áudio continua
# acumulando e tentamos no próximo parcial. No limite, se a pessoa falar sem
# pausa a consulta inteira, o comportamento degrada exatamente para o de hoje.
# ---------------------------------------------------------------------------

# Texto já transcrito por sessão, e até que segundo do áudio ele cobre.
SESSION_TEXTO: Dict[str, str] = {}
SESSION_SEGUNDOS_OK: Dict[str, float] = {}

# Falas já atribuídas durante a consulta: lista de (fala, falante) na ordem.
#
# É o que torna o finalize rápido em consulta longa. Antes, a chamada final
# devolvia um rótulo de falante para CADA fala — numa consulta de 30 minutos,
# ~150 rótulos gerados como saída, e é o volume de saída que faz o tempo crescer
# com a duração. Atribuindo durante a consulta, a chamada final só precisa
# produzir o resumo, cuja saída é curta e constante.
SESSION_FALAS: Dict[str, List[Tuple[str, str]]] = {}

# Um cadeado por sessão: o trabalho em segundo plano e o finalize disputam o
# mesmo estado. Sem isto, um recorte em andamento poderia gravar por cima do
# que o finalize acabou de ler.
_LOCKS: Dict[str, threading.Lock] = {}
_LOCKS_GUARD = threading.Lock()


def _lock_da_sessao(session_id: str) -> threading.Lock:
    with _LOCKS_GUARD:
        return _LOCKS.setdefault(session_id, threading.Lock())


# Só vale recortar quando há material suficiente: recortes muito curtos gastam
# uma chamada de API para pouco texto e multiplicam as emendas.
MIN_TRECHO_S = float(os.environ.get("TRANSCRIPTION_MIN_TRECHO_S", "45"))

# Ruído de fundo de consultório não é silêncio absoluto. -35 dB pega a pausa
# entre frases sem exigir sala tratada acusticamente.
SILENCIO_DB = os.environ.get("TRANSCRIPTION_SILENCIO_DB", "-35dB")
SILENCIO_MIN_S = float(os.environ.get("TRANSCRIPTION_SILENCIO_MIN_S", "0.4"))


def incremental_ligado() -> bool:
    """
    Indica se a transcrição durante a consulta está ativa. Ligada por padrão.

    Para voltar a transcrever tudo só no fim, defina TRANSCRIPTION_INCREMENTAL=false.
    """
    return os.environ.get("TRANSCRIPTION_INCREMENTAL", "true").strip().lower() != "false"


def atribuicao_incremental_ligada() -> bool:
    """
    Indica se a atribuição de falante acontece durante a consulta. Ligada por padrão.

    Desligada (TRANSCRIPTION_ATRIBUICAO_INCREMENTAL=false), o finalize volta a
    atribuir e resumir numa chamada só — mais lento em consulta longa, porém com
    a atribuição feita sobre o texto inteiro de uma vez. Só a atribuição muda; a
    transcrição durante a consulta continua valendo.
    """
    return os.environ.get(
        "TRANSCRIPTION_ATRIBUICAO_INCREMENTAL", "true"
    ).strip().lower() != "false"


def _duracao_pelo_cabecalho(caminho: str) -> Optional[float]:
    """Duração declarada no cabeçalho. Só existe em arquivo já finalizado."""
    try:
        r = subprocess.run(
            ["ffprobe", "-v", "error", "-show_entries", "format=duration",
             "-of", "default=noprint_wrappers=1:nokey=1", caminho],
            capture_output=True, timeout=30,
        )
        if r.returncode != 0:
            return None
        valor = float(r.stdout.decode().strip())
        return valor if valor > 0 else None
    except (ValueError, subprocess.TimeoutExpired, OSError):
        return None


def _duracao_pelos_pacotes(caminho: str) -> Optional[float]:
    """
    Duração pelo timestamp do último pacote de áudio.

    Lê os pacotes sem decodificar — custa uma passada pelo arquivo, não pelo
    som. É o que funciona no WebM em gravação, que não tem duração no cabeçalho.
    """
    try:
        r = subprocess.run(
            ["ffprobe", "-v", "error", "-select_streams", "a:0",
             "-show_entries", "packet=pts_time", "-of", "csv=p=0", caminho],
            capture_output=True, timeout=120,
        )
        if r.returncode != 0:
            return None
        for linha in reversed(r.stdout.decode().splitlines()):
            linha = linha.strip().rstrip(",")
            if linha and linha != "N/A":
                return float(linha)
        return None
    except (ValueError, subprocess.TimeoutExpired, OSError):
        return None


def duracao_segundos(audio: bytes) -> Optional[float]:
    """
    Duração do áudio em segundos. None se não der para medir.

    Tenta primeiro o cabeçalho, que é barato. O WebM que o navegador produz
    ENQUANTO grava não tem esse campo — ele só é escrito quando a gravação
    termina —, e era por isso que a transcrição durante a consulta nunca
    acontecia na prática: media None e desistia em silêncio. O segundo caminho
    lê o timestamp do último pacote, que existe desde o primeiro parcial.
    """
    if not audio:
        return None

    with tempfile.NamedTemporaryFile(suffix=".webm", delete=False) as tmp:
        tmp.write(audio)
        caminho = tmp.name

    try:
        return _duracao_pelo_cabecalho(caminho) or _duracao_pelos_pacotes(caminho)
    finally:
        try:
            os.unlink(caminho)
        except OSError:
            pass


def achar_corte_em_silencio(audio: bytes, inicio: float, fim: float) -> Optional[float]:
    """
    Procura o último silêncio entre `inicio` e `fim` e devolve onde cortar.

    Devolve None quando não há silêncio na janela — nesse caso não se corta, e o
    trecho fica para a próxima tentativa. Preferir esperar a partir uma palavra.
    """
    if fim - inicio < MIN_TRECHO_S:
        return None

    with tempfile.NamedTemporaryFile(suffix=".webm", delete=False) as tmp:
        tmp.write(audio)
        caminho = tmp.name

    try:
        r = subprocess.run(
            ["ffmpeg", "-hide_banner", "-nostats", "-i", caminho,
             "-ss", str(inicio), "-to", str(fim),
             "-af", f"silencedetect=noise={SILENCIO_DB}:d={SILENCIO_MIN_S}",
             "-f", "null", "-"],
            capture_output=True, timeout=120,
        )
        saida = r.stderr.decode(errors="replace")
    except (subprocess.TimeoutExpired, OSError):
        return None
    finally:
        try:
            os.unlink(caminho)
        except OSError:
            pass

    # Os tempos do silencedetect são ABSOLUTOS, não relativos ao trecho.
    #
    # Com -ss depois de -i, o ffmpeg decodifica desde o começo e descarta o que
    # vem antes; o filtro recebe os quadros com o carimbo de tempo original. Eu
    # somava `inicio` a esses valores, contando o deslocamento duas vezes — daí
    # o corte em 290,5s num áudio de 271,2s registrado no log, que por sua vez
    # produzia um recorte inválido ("Audio file might be corrupted").
    inicios = [float(m) for m in re.findall(r"silence_start:\s*([0-9.]+)", saida)]
    fins = [float(m) for m in re.findall(r"silence_end:\s*([0-9.]+)", saida)]

    candidatos = []
    for i, s in enumerate(inicios):
        e = fins[i] if i < len(fins) else None
        corte = (s + e) / 2 if e is not None else s + SILENCIO_MIN_S / 2
        # Precisa deixar um trecho útil para trás e não pode passar do fim.
        if corte - inicio >= MIN_TRECHO_S and corte < fim:
            candidatos.append(corte)

    return max(candidatos) if candidatos else None


def recortar(audio: bytes, inicio: float, fim: float) -> bytes:
    """
    Extrai a faixa [inicio, fim) do buffer como um arquivo MP3 independente.

    MP3 e não webm: o recorte precisa ser um arquivo completo e autossuficiente,
    e recodificar garante isso. Copiar o fluxo (-c copy) devolveria um pedaço com
    o mesmo defeito dos parciais originais — sem cabeçalho próprio.
    """
    # Faixa impossível: o ffmpeg produziria um arquivo vazio, que a API recusa
    # com "Audio file might be corrupted". Recusar aqui deixa o motivo claro.
    if fim - inicio <= 0:
        logger.warning("Recorte ignorado: faixa inválida %.1fs → %.1fs", inicio, fim)
        return b""

    with tempfile.NamedTemporaryFile(suffix=".webm", delete=False) as tmp:
        tmp.write(audio)
        entrada = tmp.name
    saida = entrada.rsplit(".", 1)[0] + "_trecho.mp3"

    try:
        r = subprocess.run(
            ["ffmpeg", "-y", "-hide_banner", "-nostats", "-i", entrada,
             "-ss", str(inicio), "-to", str(fim),
             "-vn", "-acodec", "libmp3lame", "-ar", "16000", "-ac", "1", "-b:a", "64k",
             saida],
            capture_output=True, timeout=180,
        )
        if r.returncode != 0 or not os.path.exists(saida):
            logger.warning("Recorte falhou: %s", r.stderr.decode(errors="replace")[-400:])
            return b""
        with open(saida, "rb") as f:
            return f.read()
    except (subprocess.TimeoutExpired, OSError) as e:
        logger.warning("Recorte falhou: %s", e)
        return b""
    finally:
        for p in (entrada, saida):
            try:
                os.unlink(p)
            except OSError:
                pass


def transcrever_o_que_deu(openai_client, session_id: str) -> bool:
    """
    Transcreve o trecho novo que termina em silêncio, se houver um.

    Roda em segundo plano, durante a consulta. Devolve True se avançou.

    Nada aqui é obrigatório: se falhar, o texto simplesmente não avança e o
    finalize transcreve o que faltou. Por isso engole os erros em vez de
    propagá-los — uma falha aqui não pode derrubar o envio de áudio em curso.
    """
    lock = _lock_da_sessao(session_id)
    if not lock.acquire(blocking=False):
        # Já há um recorte em andamento para esta sessão. Sair sem fazer nada é
        # correto: o próximo parcial tenta de novo.
        return False

    try:
        audio = get_audio(session_id)
        if not audio:
            return False

        ja_feito = SESSION_SEGUNDOS_OK.get(session_id, 0.0)
        total = duracao_segundos(audio)
        if total is None or total - ja_feito < MIN_TRECHO_S:
            return False

        corte = achar_corte_em_silencio(audio, ja_feito, total)
        if corte is None:
            logger.info(
                "Sem silêncio para cortar entre %.1fs e %.1fs — fica para depois",
                ja_feito, total,
            )
            return False

        trecho = recortar(audio, ja_feito, corte)
        if not trecho:
            return False

        texto = transcribe(openai_client, trecho, filename="trecho.mp3")
        if not texto:
            # Trecho sem fala reconhecível (só ruído). Avança mesmo assim: se não
            # avançasse, tentaríamos o mesmo pedaço para sempre.
            SESSION_SEGUNDOS_OK[session_id] = corte
            return True

        anterior = SESSION_TEXTO.get(session_id, "")
        SESSION_TEXTO[session_id] = (anterior + " " + texto).strip() if anterior else texto
        SESSION_SEGUNDOS_OK[session_id] = corte

        # Atribui os falantes deste trecho agora, ainda em segundo plano, para
        # que o finalize não precise atribuir a consulta inteira de uma vez.
        # Se estiver desligado ou falhar, SESSION_FALAS fica vazio e o finalize
        # cai no caminho antigo (atribuir tudo no fim) — nada se perde.
        if atribuicao_incremental_ligada():
            falas_trecho = split_into_utterances(texto)
            if falas_trecho:
                falantes = atribuir_falantes(openai_client, falas_trecho)
                SESSION_FALAS.setdefault(session_id, []).extend(
                    zip(falas_trecho, falantes)
                )

        logger.info(
            "Transcrição parcial: %.1fs → %.1fs de %.1fs (%d caracteres, %d falas atribuídas)",
            ja_feito, corte, total,
            len(SESSION_TEXTO[session_id]),
            len(SESSION_FALAS.get(session_id, [])),
        )
        return True
    except Exception as e:
        logger.warning("Transcrição parcial falhou (o finalize cobre): %s", e)
        return False
    finally:
        lock.release()


def transcricao_completa(openai_client, session_id: str) -> str:
    """
    Devolve a transcrição da sessão inteira, no finalize.

    Aproveita o que já foi transcrito durante a consulta e transcreve apenas o
    que sobrou. Se nada foi adiantado — porque o incremental está desligado,
    falhou, ou a pessoa falou sem pausas — transcreve tudo, exatamente como antes.
    """
    lock = _lock_da_sessao(session_id)
    with lock:
        audio = get_audio(session_id)
        if not audio:
            return ""

        ja_feito = SESSION_SEGUNDOS_OK.get(session_id, 0.0)
        adiantado = SESSION_TEXTO.get(session_id, "")

        if ja_feito <= 0 or not adiantado:
            return transcribe(openai_client, audio)

        total = duracao_segundos(audio)
        if total is None:
            # Sem saber a duração não dá para recortar com segurança. Refazer o
            # todo custa tempo, mas é o único caminho que não perde fala.
            logger.warning("Duração desconhecida no finalize — transcrevendo tudo")
            return transcribe(openai_client, audio)

        restante = total - ja_feito
        if restante <= 0.5:
            return adiantado

        trecho = recortar(audio, ja_feito, total)
        if not trecho:
            logger.warning("Recorte final falhou — transcrevendo tudo")
            return transcribe(openai_client, audio)

        cauda = transcribe(openai_client, trecho, filename="cauda.mp3")
        logger.info(
            "Finalize: %.1fs já transcritos, %.1fs de cauda",
            ja_feito, restante,
        )
        return (adiantado + " " + cauda).strip() if cauda else adiantado


def finalizar_com_atribuicao_pronta(
    openai_client, session_id: str, summary_spec: str
) -> Optional[Tuple[List[str], List[str], str, str]]:
    """
    Finalize rápido: aproveita as falas já atribuídas durante a consulta.

    Devolve (falas, falantes, resumo, transcrição) ou None.

    None significa "não havia atribuição adiantada" — a consulta foi curta, o
    incremental estava desligado, ou falhou. Nesse caso quem chamou usa o caminho
    de sempre (atribuir e resumir a consulta inteira de uma vez). É o que mantém
    a coisa à prova de falha: o ganho é oportunista, a correção é garantida.

    O trabalho aqui é pequeno de propósito: transcreve só a cauda, atribui só a
    cauda, e faz UMA chamada de resumo cuja saída não cresce com a duração.
    """
    if not atribuicao_incremental_ligada():
        return None

    lock = _lock_da_sessao(session_id)
    with lock:
        falas_prontas = list(SESSION_FALAS.get(session_id, []))
        if not falas_prontas:
            return None  # nada adiantado — cai no caminho antigo

        audio = get_audio(session_id)
        if not audio:
            return None

        adiantado_texto = SESSION_TEXTO.get(session_id, "")
        ja_feito = SESSION_SEGUNDOS_OK.get(session_id, 0.0)
        total = duracao_segundos(audio)

        # Transcreve e atribui a cauda — o pedaço gravado desde o último corte,
        # que ainda não passou pelo trabalho de segundo plano.
        cauda_texto = ""
        if total is not None and total - ja_feito > 0.5:
            trecho = recortar(audio, ja_feito, total)
            if trecho:
                cauda_texto = transcribe(openai_client, trecho, filename="cauda.mp3")

        falas = [f for f, _ in falas_prontas]
        falantes = [s for _, s in falas_prontas]

        if cauda_texto:
            falas_cauda = split_into_utterances(cauda_texto)
            if falas_cauda:
                falantes_cauda = atribuir_falantes(openai_client, falas_cauda)
                falas.extend(falas_cauda)
                falantes.extend(falantes_cauda)

        transcript = (adiantado_texto + " " + cauda_texto).strip() if cauda_texto else adiantado_texto

        logger.info(
            "Finalize rápido: %d falas já atribuídas + %.1fs de cauda",
            len(falas_prontas), (total - ja_feito) if total else 0.0,
        )

    # Fora do cadeado: a chamada de resumo é a parte demorada e não mexe no
    # estado da sessão. Segurá-lo aqui só bloquearia parciais tardios à toa.
    resumo = resumir_falas_atribuidas(openai_client, falas, falantes, summary_spec)
    return falas, falantes, resumo, transcript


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


# Só a Parte 1, para rodar durante a consulta sobre um trecho pequeno.
ATRIBUICAO_SO_FALANTE = """Você recebe algumas falas de uma consulta médica em português do Brasil, numeradas.

Diga quem falou cada uma. Use exatamente um destes valores:
  "medico"      — quem conduz a consulta, pergunta, examina, orienta, prescreve
  "paciente"    — quem relata sintomas, responde, descreve queixas
  "terceiro"    — acompanhante, familiar ou outra pessoa presente
  "indefinido"  — quando não há como decidir pelo conteúdo

Falas curtas como "sim", "certo" ou "uhum" seguem o turno de conversa em volta.
NÃO reescreva, corrija nem resuma as falas. Devolva só índice e falante.

Responda com um único objeto JSON, sem cercas de código e sem texto em volta:
{"falantes": [{"i": 0, "f": "medico"}, {"i": 1, "f": "paciente"}]}

Uma entrada para cada fala recebida, na ordem."""


def atribuir_falantes(openai_client, utterances: List[str]) -> List[str]:
    """
    Atribui falante a um lote de falas, sem gerar resumo.

    Roda durante a consulta, sobre o trecho recém-transcrito. Como cada trecho é
    curto, a saída é curta — ao contrário da atribuição da consulta inteira, que
    era o que pesava no finalize. Falha vira "indefinido", nunca exceção.
    """
    if not utterances:
        return []

    numbered = "\n".join(f"{i}: {text}" for i, text in enumerate(utterances))

    try:
        response = openai_client.chat.completions.create(
            model=SUMMARY_MODEL,
            messages=[
                {"role": "system", "content": "Responde sempre em JSON válido."},
                {"role": "user", "content": f"{ATRIBUICAO_SO_FALANTE}\n\nFALAS:\n{numbered}"},
            ],
            response_format={"type": "json_object"},
        )
        content = response.choices[0].message.content or "{}"
    except Exception as e:
        logger.warning("Atribuição do trecho falhou (fica indefinido): %s", e)
        return ["indefinido"] * len(utterances)

    speakers, _ = _parse_attribution(content, len(utterances))
    return speakers


def resumir_falas_atribuidas(
    openai_client,
    utterances: List[str],
    speakers: List[str],
    summary_spec: str,
) -> str:
    """
    Gera SÓ o resumo, a partir das falas já rotuladas.

    A saída é apenas o resumo — curta e de tamanho constante —, então o tempo do
    finalize deixa de crescer com a duração da consulta. O modelo recebe o
    diálogo inteiro rotulado, então escreve o resumo com o contexto completo,
    mesmo que os rótulos tenham sido decididos em pedaços durante a consulta.
    """
    if not utterances:
        return ""

    rotulo = {"medico": "MÉDICO", "paciente": "PACIENTE",
              "terceiro": "TERCEIRO", "indefinido": "?"}
    linhas = []
    for i, fala in enumerate(utterances):
        quem = rotulo.get(speakers[i] if i < len(speakers) else "indefinido", "?")
        linhas.append(f"{quem}: {fala}")
    dialogo = "\n".join(linhas)

    instrucoes = (
        "Você recebe a transcrição de uma consulta médica em português do Brasil, "
        "com o falante já indicado em cada linha. Gere o resumo estruturado "
        "seguindo exatamente o formato abaixo. Responda apenas com o resumo em "
        "markdown, sem JSON e sem texto em volta.\n\n" + summary_spec
    )

    try:
        response = openai_client.chat.completions.create(
            model=SUMMARY_MODEL,
            messages=[
                {"role": "system", "content": (
                    "Você é um assistente médico especializado em documentação clínica."
                )},
                {"role": "user", "content": f"{instrucoes}\n\nDIÁLOGO:\n{dialogo}"},
            ],
        )
        resumo = (response.choices[0].message.content or "").strip()
    except Exception as e:
        logger.error("Resumo a partir das falas atribuídas falhou: %s", e)
        raise

    logger.info(
        "Resumo gerado a partir de %d falas já atribuídas — %d caracteres",
        len(utterances), len(resumo),
    )
    return resumo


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
