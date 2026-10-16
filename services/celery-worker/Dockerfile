FROM python:3.11-slim
WORKDIR /app
RUN apt-get update && apt-get install -y --no-install-recommends git ca-certificates \
    && rm -rf /var/lib/apt/lists/*
COPY services/shared /app/shared
RUN pip install --no-cache-dir /app/shared \
    && pip install --no-cache-dir --no-deps \
        "git+https://github.com/Kotak-Neo/Kotak-neo-api-v2.git@v2.0.2#egg=neo_api_client"
COPY services/celery-worker /app/celery-worker
RUN pip install --no-cache-dir -r /app/celery-worker/requirements.txt
ENV PYTHONPATH=/app/celery-worker
WORKDIR /app/celery-worker
CMD ["celery", "-A", "app.worker.celery_app", "worker", "--loglevel=info"]
