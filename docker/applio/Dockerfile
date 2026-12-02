FROM python:3.12-slim

ARG APPLIO_REPO=https://github.com/IAHispano/Applio.git
ARG APPLIO_REF=main
ARG TORCH_INDEX_URL=https://download.pytorch.org/whl/cpu

ENV PYTHONUNBUFFERED=1 \
    PYTHONDONTWRITEBYTECODE=1 \
    PIP_NO_CACHE_DIR=1 \
    APPLIO_DIR=/app/Applio \
    RVC_MODELS_DIR=/app/rvc_models

RUN apt-get update && apt-get install -y --no-install-recommends \
    build-essential \
    curl \
    ffmpeg \
    git \
    libsndfile1 \
    libportaudio2 \
    && rm -rf /var/lib/apt/lists/*

WORKDIR /app

RUN git clone --depth 1 --branch "${APPLIO_REF}" "${APPLIO_REPO}" /app/Applio

WORKDIR /app/Applio

RUN pip install --no-cache-dir --upgrade pip \
    && pip install --no-cache-dir --index-url "${TORCH_INDEX_URL}" torch==2.11.0 torchaudio==2.11.0 \
    && grep -vE '^(torch|torchaudio)==' requirements-engine.txt > /tmp/req-engine-notorch.txt \
    && pip install --no-cache-dir -r /tmp/req-engine-notorch.txt python-multipart \
    && rm -f /tmp/req-engine-notorch.txt

COPY server.py /app/server.py

RUN mkdir -p /app/rvc_models /app/Applio/rvc/models

WORKDIR /app
EXPOSE 6969

HEALTHCHECK --interval=30s --timeout=10s --start-period=30s --retries=3 \
    CMD curl -f http://localhost:6969/health || exit 1

CMD ["python", "-m", "uvicorn", "server:app", "--host", "0.0.0.0", "--port", "6969"]
