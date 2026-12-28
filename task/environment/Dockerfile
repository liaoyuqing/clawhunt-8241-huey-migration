# Harbor environment image: Python 3.11 + pinned psycopg/pytest; the Huey 3.0.3 workspace is baked in.
FROM python:3.11-slim-bookworm@sha256:239247b4474bd06f64928957080b8b3f0e6b889288c1d1c9cbe77ad489628254

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    PIP_NO_CACHE_DIR=1 \
    PYTHONPATH=/app

RUN pip install --no-cache-dir "psycopg[binary]==3.2.3" "pytest==8.3.4"

COPY app /app
WORKDIR /app

CMD ["sleep", "infinity"]
