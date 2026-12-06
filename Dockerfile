FROM python:3.11-slim

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    PYTHONPATH=/app/src \
    LENS_MOUNT_HOST=0.0.0.0 \
    LENS_MOUNT_PORT=8000 \
    LENS_MOUNT_DB_PATH=/app/data/lens_mount_query.db \
    LENS_MOUNT_POLICY_PATH=/app/configs/mount_lexicon_policy.json \
    LENS_MOUNT_SEED_PATH=/app/sample_data/mount_lexicon_seed.json

WORKDIR /app

COPY pyproject.toml requirements.txt ./
COPY configs ./configs
COPY src ./src
COPY sample_data ./sample_data
COPY docs ./docs
COPY tests ./tests

RUN mkdir -p /app/data

EXPOSE 8000

HEALTHCHECK --interval=15s --timeout=3s --start-period=5s --retries=3 \
    CMD python3 -c "import urllib.request; urllib.request.urlopen('http://127.0.0.1:8000/healthz', timeout=2)"

CMD ["python3", "-m", "lens_mount_query.server", "--host", "0.0.0.0", "--port", "8000"]
