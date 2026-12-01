# Unified single-service Cloud Run container for SciAIGov (FastAPI + FDL.ai SPA + validators)
FROM python:3.12-slim

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    PORT=8080

RUN apt-get update && apt-get install -y --no-install-recommends \
      ca-certificates \
      curl \
    && rm -rf /var/lib/apt/lists/*

# Install non-root runtime user
RUN useradd --create-home --uid 10001 sciaigov
WORKDIR /app

COPY pyproject.toml README.md config.yaml.example ./
COPY sciaigov ./sciaigov
COPY web ./web

RUN pip install --no-cache-dir --upgrade pip \
    && pip install --no-cache-dir .

USER sciaigov
EXPOSE 8080

CMD ["sh", "-c", "uvicorn sciaigov.main:app --host 0.0.0.0 --port ${PORT:-8080}"]
