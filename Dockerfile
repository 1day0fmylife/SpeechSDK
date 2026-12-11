FROM python:3.12-slim@sha256:5b5fe805d367f8f5a359ded6ab2652b7f9a206453ee6ee789c0045ba6ec15016
COPY --from=ghcr.io/astral-sh/uv:0.11.3 /uv /usr/local/bin/uv
RUN apt-get update && apt-get install -y --no-install-recommends git ffmpeg && rm -rf /var/lib/apt/lists/*
WORKDIR /app
COPY pyproject.toml uv.lock ./
RUN uv sync --locked --no-dev --no-install-project
ARG ENGINE=mock
ARG GIGAAM_REF=e9bbf2e773eedd217c6f0d3b89b9728c41332b7d
ARG TORCH_VERSION=2.11.0
ARG TORCHAUDIO_VERSION=2.11.1
ARG TORCH_INDEX_URL=https://download.pytorch.org/whl/cpu
RUN if [ "$ENGINE" = gigaam ]; then \
    echo "$GIGAAM_REF" | grep -Eq '^[0-9a-f]{40}$' && \
    uv pip install --python /app/.venv/bin/python --index-url "$TORCH_INDEX_URL" \
    "torch==$TORCH_VERSION" "torchaudio==$TORCHAUDIO_VERSION" && \
    uv pip install --python /app/.venv/bin/python \
    "gigaam @ git+https://github.com/salute-developers/GigaAM.git@$GIGAAM_REF"; \
    elif [ "$ENGINE" != mock ]; then exit 1; fi
RUN useradd --uid 10001 --create-home speech && mkdir /models && chown speech:speech /models
COPY speechkit ./speechkit
USER speech
ENV PYTHONUNBUFFERED=1 SPEECH_ENGINE=$ENGINE SPEECH_CACHE=/models PATH="/app/.venv/bin:$PATH"
EXPOSE 8080
CMD ["uvicorn","speechkit.app:app","--host","0.0.0.0","--port","8080","--workers","1","--no-access-log","--limit-concurrency","64"]