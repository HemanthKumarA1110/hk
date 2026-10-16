FROM python:3.11-slim
WORKDIR /app
RUN apt-get update && apt-get install -y --no-install-recommends git ca-certificates \
    && rm -rf /var/lib/apt/lists/*
COPY services/shared /app/shared
RUN pip install --no-cache-dir /app/shared \
    && pip install --no-cache-dir --no-deps \
        "git+https://github.com/Kotak-Neo/Kotak-neo-api-v2.git@v2.0.2#egg=neo_api_client"
COPY services/market-data-service /app/market-data-service
RUN pip install --no-cache-dir -r /app/market-data-service/requirements.txt
ENV PYTHONPATH=/app/market-data-service
WORKDIR /app/market-data-service
EXPOSE 8002
CMD ["uvicorn", "app.main:app", "--host", "0.0.0.0", "--port", "8002"]
