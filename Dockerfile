FROM python:3.12-slim
ARG GIGAAM_REF
RUN apt-get update && apt-get install -y --no-install-recommends git ffmpeg && rm -rf /var/lib/apt/lists/*
WORKDIR /app
COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt
ARG ENGINE=mock
RUN if [ "$ENGINE" = gigaam ]; then \
    echo "$GIGAAM_REF" | grep -Eq '^[0-9a-f]{40}$' && \
    pip install --no-cache-dir "gigaam[torch] @ git+https://github.com/salute-developers/GigaAM.git@$GIGAAM_REF"; \
    elif [ "$ENGINE" != mock ]; then exit 1; fi
RUN useradd --uid 10001 --create-home speech && mkdir /models && chown speech:speech /models
COPY speechkit ./speechkit
USER speech
ENV PYTHONUNBUFFERED=1 SPEECH_ENGINE=$ENGINE SPEECH_CACHE=/models
EXPOSE 8080
CMD ["uvicorn","speechkit.app:app","--host","0.0.0.0","--port","8080","--workers","1","--no-access-log","--limit-concurrency","64"]
