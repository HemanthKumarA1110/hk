FROM python:3.11-slim
WORKDIR /app
RUN apt-get update && apt-get install -y --no-install-recommends git ca-certificates \
    && rm -rf /var/lib/apt/lists/*
COPY services/shared /app/shared
COPY vendor/neo-api-client /app/vendor/neo-api-client
RUN pip install --no-cache-dir /app/shared \
    && pip install --no-cache-dir --no-deps /app/vendor/neo-api-client
COPY services/order-execution-engine /app/order-execution-engine
RUN pip install --no-cache-dir -r /app/order-execution-engine/requirements.txt
ENV PYTHONPATH=/app/order-execution-engine
WORKDIR /app/order-execution-engine
EXPOSE 8006
CMD ["uvicorn", "app.main:app", "--host", "0.0.0.0", "--port", "8006"]
