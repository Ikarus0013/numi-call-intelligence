FROM python:3.11-slim

WORKDIR /app

RUN apt-get update && apt-get install -y --no-install-recommends \
    gcc \
    libpq-dev \
    ffmpeg \
    && rm -rf /var/lib/apt/lists/*

COPY pyproject.toml .
RUN pip install --no-cache-dir -e .

# NUM-739: pre-bake whichever Whisper model the runtime will use. The build
# arg must match the WHISPER_MODEL_NAME env on the deployed container so
# `init_whisper_model()` does NOT trigger a first-run HF download at app
# startup (cold-start would otherwise take minutes on a 2-core staging box
# and trip the warmup timeout).
ARG WHISPER_MODEL_NAME=large-v3
ENV WHISPER_MODEL_NAME=${WHISPER_MODEL_NAME}
ENV HF_HOME=/app/.cache/huggingface
RUN python -c "import os; from faster_whisper import WhisperModel; WhisperModel(os.environ['WHISPER_MODEL_NAME'], device='cpu', compute_type='int8')"

COPY . .

EXPOSE 8000

CMD ["uvicorn", "app.main:app", "--host", "0.0.0.0", "--port", "8000"]
