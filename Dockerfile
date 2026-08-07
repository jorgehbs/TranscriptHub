# TranscriptHub — imagem para Railway (ou qualquer host de contêiner).
#
# Por que Dockerfile e não o builder automático: o serviço converte áudio com
# ffmpeg via subprocess (main.py), e o builder Python padrão não o instala.
# No Replit ele vinha dos pacotes nix; aqui é declarado explicitamente.

FROM python:3.11-slim

RUN apt-get update \
    && apt-get install -y --no-install-recommends ffmpeg \
    && rm -rf /var/lib/apt/lists/*

WORKDIR /app

COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt

COPY . .

# A plataforma injeta PORT (Railway usa isso); sem ela, 5000 — o mesmo do Replit.
# Timeouts iguais aos do .replit: worker morto custa todas as sessões em memória.
CMD python -m gunicorn main:app \
    --bind 0.0.0.0:${PORT:-5000} \
    --worker-class uvicorn.workers.UvicornWorker \
    --timeout 300 \
    --graceful-timeout 300
