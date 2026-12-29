FROM python:3.11-slim
WORKDIR /app
RUN apt-get update && apt-get install -y --no-install-recommends git ca-certificates \
    && rm -rf /var/lib/apt/lists/*
COPY services/shared /app/shared
COPY vendor/neo-api-client /app/vendor/neo-api-client
RUN pip install --no-cache-dir /app/shared \
    && pip install --no-cache-dir --no-deps /app/vendor/neo-api-client
COPY services/celery-worker /app/celery-worker
RUN pip install --no-cache-dir -r /app/celery-worker/requirements.txt
ENV PYTHONPATH=/app/celery-worker
WORKDIR /app/celery-worker
CMD ["celery", "-A", "app.worker.celery_app", "worker", "--loglevel=info"]
