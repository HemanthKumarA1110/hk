#!/bin/bash
# Runs on the Vultr VPS over SSH. Expects:
#   PUBLIC_HOST     Vultr public IPv4
# Package already extracted to /opt/trading-bot/app OR tarball at /tmp/trading-bot-package.tgz
# .env already present at /opt/trading-bot/app/.env (scp'd separately; never in the tarball)

set -euo pipefail

ROOT=/opt/trading-bot
APP="${ROOT}/app"
mkdir -p "$ROOT"

if [[ -f /tmp/trading-bot-package.tgz ]]; then
  echo "Extracting package to ${APP}"
  rm -rf "${APP}"
  mkdir -p "${APP}"
  tar -xzf /tmp/trading-bot-package.tgz -C "${APP}"
  rm -f /tmp/trading-bot-package.tgz
fi

cd "${APP}"

if [[ ! -f .env ]]; then
  echo "ERROR: .env missing on host. scp secrets before deploy (never commit .env)."
  exit 1
fi

if [[ -z "${PUBLIC_HOST:-}" ]]; then
  PUBLIC_HOST="$(curl -4 -sf https://ifconfig.me/ip || curl -4 -sf https://api.ipify.org || true)"
fi
if [[ -z "${PUBLIC_HOST:-}" ]]; then
  echo "ERROR: PUBLIC_HOST not set and could not detect public IP."
  exit 1
fi

# Force Vultr-facing production values
grep -q '^PUBLIC_HOST=' .env && sed -i "s/^PUBLIC_HOST=.*/PUBLIC_HOST=${PUBLIC_HOST}/" .env || echo "PUBLIC_HOST=${PUBLIC_HOST}" >> .env
grep -q '^ENV=' .env && sed -i 's/^ENV=.*/ENV=production/' .env || echo "ENV=production" >> .env
grep -q '^CORS_ORIGINS=' .env && sed -i "s|^CORS_ORIGINS=.*|CORS_ORIGINS=http://${PUBLIC_HOST}|" .env || echo "CORS_ORIGINS=http://${PUBLIC_HOST}" >> .env
grep -q '^ANGEL_CLIENT_PUBLIC_IP=' .env && sed -i "s/^ANGEL_CLIENT_PUBLIC_IP=.*/ANGEL_CLIENT_PUBLIC_IP=${PUBLIC_HOST}/" .env || echo "ANGEL_CLIENT_PUBLIC_IP=${PUBLIC_HOST}" >> .env
grep -q '^REDIS_URL=' .env && sed -i 's|^REDIS_URL=.*|REDIS_URL=redis://redis:6379/0|' .env || echo "REDIS_URL=redis://redis:6379/0" >> .env
grep -q '^ALLOW_PUBLIC_REGISTRATION=' .env && sed -i 's/^ALLOW_PUBLIC_REGISTRATION=.*/ALLOW_PUBLIC_REGISTRATION=false/' .env || echo "ALLOW_PUBLIC_REGISTRATION=false" >> .env
grep -q '^EXPOSE_SERVICE_REGISTRY=' .env && sed -i 's/^EXPOSE_SERVICE_REGISTRY=.*/EXPOSE_SERVICE_REGISTRY=false/' .env || echo "EXPOSE_SERVICE_REGISTRY=false" >> .env
grep -q '^ENABLE_OPENAPI_DOCS=' .env && sed -i 's/^ENABLE_OPENAPI_DOCS=.*/ENABLE_OPENAPI_DOCS=false/' .env || echo "ENABLE_OPENAPI_DOCS=false" >> .env

# Production rejects default traderpass — generate a strong DB password once per host
DB_PASS_FILE=/opt/trading-bot/db_password
if [[ -f "$DB_PASS_FILE" ]]; then
  DB_PASS="$(cat "$DB_PASS_FILE")"
else
  DB_PASS="$(openssl rand -hex 24)"
  umask 077
  echo -n "$DB_PASS" > "$DB_PASS_FILE"
fi
DB_URL="postgresql+psycopg2://trader:${DB_PASS}@postgres:5432/trading"
grep -q '^POSTGRES_PASSWORD=' .env && sed -i "s/^POSTGRES_PASSWORD=.*/POSTGRES_PASSWORD=${DB_PASS}/" .env || echo "POSTGRES_PASSWORD=${DB_PASS}" >> .env
grep -q '^DATABASE_URL=' .env && sed -i "s|^DATABASE_URL=.*|DATABASE_URL=${DB_URL}|" .env || echo "DATABASE_URL=${DB_URL}" >> .env

# Ensure Docker is available (cloud-init may still be finishing)
if ! command -v docker >/dev/null 2>&1; then
  echo "Docker not found — installing via get.docker.com ..."
  curl -fsSL https://get.docker.com | sh
  systemctl enable --now docker
fi

COMPOSE=(docker compose -f docker-compose.yml -f docker-compose.prod.yml -f docker-compose.vultr.yml)

echo "Starting Compose stack..."
# Keep Postgres/Redis volumes on code deploys so live orders and history survive.
# Set WIPE_VOLUMES=1 only for a first-time password reset.
if [[ "${WIPE_VOLUMES:-0}" == "1" ]]; then
  echo "WIPE_VOLUMES=1 - removing Compose volumes"
  "${COMPOSE[@]}" down -v --remove-orphans || true
else
  "${COMPOSE[@]}" down --remove-orphans || true
fi
"${COMPOSE[@]}" up -d --build --remove-orphans

echo "Waiting for frontend health..."
for i in $(seq 1 90); do
  if curl -sf http://127.0.0.1/health >/dev/null 2>&1; then
    echo "OK - trading bot is up on http://${PUBLIC_HOST}/"
    "${COMPOSE[@]}" ps
    exit 0
  fi
  if curl -sf http://127.0.0.1:8000/health >/dev/null 2>&1 && curl -sf http://127.0.0.1/ >/dev/null 2>&1; then
    echo "OK - api and frontend responding on http://${PUBLIC_HOST}/"
    "${COMPOSE[@]}" ps
    exit 0
  fi
  sleep 5
done

echo "WARN: health check timed out. Recent logs:"
"${COMPOSE[@]}" logs --tail=80 api-gateway frontend auth-service || true
exit 1
