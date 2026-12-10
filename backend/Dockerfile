FROM python:3.12-slim

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    PIP_NO_CACHE_DIR=1 \
    CRAWL4_AI_BASE_DIRECTORY=/tmp/crawl4ai \
    PLAYWRIGHT_BROWSERS_PATH=/ms-playwright

WORKDIR /app

# Dependencias del sistema necesarias para compilar ruedas Python si hace falta y Playwright
RUN apt-get update && apt-get install -y --no-install-recommends \
    build-essential \
    curl \
    ca-certificates \
    && rm -rf /var/lib/apt/lists/*

COPY pyproject.toml ./
COPY app ./app

RUN pip install --upgrade pip \
    && pip install . \
    && mkdir -p /tmp/crawl4ai \
    && playwright install --with-deps chromium \
    && crawl4ai-setup

EXPOSE 8000

CMD ["sh", "-c", "mkdir -p /tmp/crawl4ai && uvicorn app.main:app --host 0.0.0.0 --port ${PORT:-8000}"]
