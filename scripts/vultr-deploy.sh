#!/usr/bin/env bash
# Deploy trading-bot to Vultr VPS via API + SSH + Docker Compose.
# Usage (from repo root):
#   export VULTR_API_KEY=...
#   ./scripts/vultr-deploy.sh
# Optional env/flags:
#   REGION=blr PLAN=vc2-4c-8gb ./scripts/vultr-deploy.sh
#   ./scripts/vultr-deploy.sh --deploy-only --ip 1.2.3.4
#   ./scripts/vultr-deploy.sh --provision-only
#   ./scripts/vultr-deploy.sh --destroy --instance-id <uuid>
#
# Never commits .env. Does not touch AWS resources.

set -euo pipefail

ROOT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
cd "$ROOT_DIR"

REGION="${REGION:-blr}"
PLAN="${PLAN:-vc2-4c-8gb}"
LABEL="${LABEL:-trading-bot}"
SSH_USER="${SSH_USER:-root}"
SSH_KEY_PATH="${SSH_KEY_PATH:-}"
API_KEY="${VULTR_API_KEY:-}"
EXISTING_IP=""
INSTANCE_ID=""
PROVISION_ONLY=0
DEPLOY_ONLY=0
DESTROY=0
WIPE_VOLUMES=0

while [[ $# -gt 0 ]]; do
  case "$1" in
    --region) REGION="$2"; shift 2 ;;
    --plan) PLAN="$2"; shift 2 ;;
    --label) LABEL="$2"; shift 2 ;;
    --ssh-key) SSH_KEY_PATH="$2"; shift 2 ;;
    --ssh-user) SSH_USER="$2"; shift 2 ;;
    --api-key) API_KEY="$2"; shift 2 ;;
    --ip|--existing-ip) EXISTING_IP="$2"; shift 2 ;;
    --instance-id) INSTANCE_ID="$2"; shift 2 ;;
    --provision-only) PROVISION_ONLY=1; shift ;;
    --deploy-only) DEPLOY_ONLY=1; shift ;;
    --destroy) DESTROY=1; shift ;;
    --wipe-volumes) WIPE_VOLUMES=1; shift ;;
    -h|--help)
      sed -n '2,14p' "$0"
      exit 0
      ;;
    *) echo "Unknown arg: $1"; exit 1 ;;
  esac
done

vultr_api() {
  local method="$1" path="$2" data="${3:-}"
  local args=(-sS -X "$method" -H "Authorization: Bearer ${API_KEY}" -H "Content-Type: application/json")
  if [[ -n "$data" ]]; then
    args+=(-d "$data")
  fi
  curl "${args[@]}" "https://api.vultr.com/v2${path}"
}

print_missing_creds() {
  cat <<'EOF'

Vultr API credentials were NOT found on this machine.
No instance was provisioned. Artifacts under infra/vultr/ and scripts/vultr-deploy.* are ready.

Provide these, then re-run ./scripts/vultr-deploy.sh :
  1. Vultr API token  ->  export VULTR_API_KEY='…'
  2. SSH key pair     ->  --ssh-key ~/.ssh/id_ed25519  (with .pub sibling)
  3. Region / plan    ->  defaults: blr / vc2-4c-8gb (~$40/mo)
  4. Repo .env        ->  JWT_SECRET, ENCRYPTION_KEY, Angel One ANGEL_* (never commit)
  5. After deploy     ->  register the printed public IP in Angel One SmartAPI

Docs: infra/vultr/README.md
AWS app left untouched: http://16.192.115.204/
EOF
}

resolve_ssh_key() {
  if [[ -n "$SSH_KEY_PATH" ]]; then
    [[ -f "$SSH_KEY_PATH" ]] || { echo "SSH key not found: $SSH_KEY_PATH"; exit 1; }
    echo "$SSH_KEY_PATH"
    return
  fi
  for c in "$HOME/.ssh/id_ed25519" "$HOME/.ssh/id_rsa"; do
    if [[ -f "$c" ]]; then
      echo "$c"
      return
    fi
  done
  echo "No SSH private key found. Pass --ssh-key" >&2
  exit 1
}

if [[ "$DESTROY" -eq 1 ]]; then
  [[ -n "$API_KEY" ]] || { echo "Destroy requires VULTR_API_KEY"; exit 1; }
  [[ -n "$INSTANCE_ID" ]] || { echo "Pass --instance-id <uuid>"; exit 1; }
  echo "Destroying Vultr instance $INSTANCE_ID ..."
  vultr_api DELETE "/instances/${INSTANCE_ID}" >/dev/null
  echo "Destroy requested."
  exit 0
fi

if [[ "$DEPLOY_ONLY" -eq 0 && -z "$API_KEY" ]]; then
  print_missing_creds
  exit 2
fi

[[ -f .env ]] || { echo "Missing .env — copy .env.example and configure secrets first."; exit 1; }

SSH_KEY="$(resolve_ssh_key)"
PUB_KEY="${SSH_KEY}.pub"
[[ -f "$PUB_KEY" ]] || { echo "Public key missing: $PUB_KEY"; exit 1; }

PUBLIC_IP="$EXISTING_IP"
CREATED_ID="$INSTANCE_ID"

if [[ "$DEPLOY_ONLY" -eq 0 ]]; then
  PUB_CONTENT="$(tr -d '\r\n' < "$PUB_KEY")"
  KEYS_JSON="$(vultr_api GET /ssh-keys)"

  # jq required for API JSON (PowerShell script has no jq dependency)
  if ! command -v jq >/dev/null 2>&1; then
    echo "ERROR: jq is required for ./scripts/vultr-deploy.sh provisioning. Install jq or use scripts/vultr-deploy.ps1"
    exit 1
  fi

  SSHKEY_ID="$(echo "$KEYS_JSON" | jq -r --arg pub "$PUB_CONTENT" --arg name "trading-bot-local" '
    (.ssh_keys // [])
    | map(select(.ssh_key==$pub or .name==$name))
    | .[0].id // empty')"
  if [[ -z "$SSHKEY_ID" ]]; then
    CREATE_KEY="$(vultr_api POST /ssh-keys "$(jq -nc --arg n trading-bot-local --arg k "$PUB_CONTENT" '{name:$n,ssh_key:$k}')")"
    SSHKEY_ID="$(echo "$CREATE_KEY" | jq -r '.ssh_key.id')"
  fi
  OS_ID="$(vultr_api GET /os | jq -r '
    [.os[] | select(.family=="ubuntu" and .arch=="x64" and (.name|test("24.04")))]
    | .[0].id')"
  [[ -n "$OS_ID" && "$OS_ID" != "null" ]] || { echo "Could not resolve Ubuntu 24.04 OS id"; exit 1; }
  USER_DATA_B64="$(base64 -w0 < infra/vultr/cloud-init.yaml 2>/dev/null || base64 < infra/vultr/cloud-init.yaml | tr -d '\n')"
  CREATE_BODY="$(jq -nc \
    --arg region "$REGION" \
    --arg plan "$PLAN" \
    --argjson os_id "$OS_ID" \
    --arg label "$LABEL" \
    --arg sshkey "$SSHKEY_ID" \
    --arg user_data "$USER_DATA_B64" \
    '{region:$region,plan:$plan,os_id:$os_id,label:$label,hostname:$label,
      sshkey_id:[$sshkey],user_data:$user_data,backups:"disabled",enable_ipv6:false}')"
  echo "Creating Vultr instance label=$LABEL region=$REGION plan=$PLAN ..."
  CREATED="$(vultr_api POST /instances "$CREATE_BODY")"
  CREATED_ID="$(echo "$CREATED" | jq -r '.instance.id')"
  for _ in $(seq 1 60); do
    sleep 10
    INST="$(vultr_api GET "/instances/${CREATED_ID}")"
    STATUS="$(echo "$INST" | jq -r '.instance.status')"
    POWER="$(echo "$INST" | jq -r '.instance.power_status')"
    PUBLIC_IP="$(echo "$INST" | jq -r '.instance.main_ip')"
    echo "status=$STATUS power=$POWER ip=$PUBLIC_IP"
    if [[ "$STATUS" == "active" && "$POWER" == "running" && "$PUBLIC_IP" != "null" && "$PUBLIC_IP" != "0.0.0.0" ]]; then
      break
    fi
  done

  [[ -n "$PUBLIC_IP" && "$PUBLIC_IP" != "0.0.0.0" && "$PUBLIC_IP" != "null" ]] || { echo "No public IP"; exit 1; }
  sleep 20
  echo "Waiting for SSH..."
  for _ in $(seq 1 60); do
    if ssh -i "$SSH_KEY" -o StrictHostKeyChecking=accept-new -o ConnectTimeout=5 -o BatchMode=yes \
      "${SSH_USER}@${PUBLIC_IP}" "echo ok" >/dev/null 2>&1; then
      break
    fi
    sleep 8
  done

  if [[ "$PROVISION_ONLY" -eq 1 ]]; then
    echo "Provision complete. Public IP=$PUBLIC_IP InstanceId=$CREATED_ID"
    echo "Next: ./scripts/vultr-deploy.sh --deploy-only --ip $PUBLIC_IP"
    echo "Angel One SmartAPI: register public IP $PUBLIC_IP"
    exit 0
  fi
else
  [[ -n "$PUBLIC_IP" ]] || { echo "--deploy-only requires --ip"; exit 1; }
fi

PKG_DIR="$(mktemp -d)"
PKG_FILE="$(mktemp -t trading-bot-vultr-XXXXXX).tgz"
trap 'rm -rf "$PKG_DIR" "$PKG_FILE"' EXIT

# Package without .env / bulky dirs
rsync -a --exclude '.git' --exclude 'node_modules' --exclude '.venv' --exclude 'venv' \
  --exclude '__pycache__' --exclude '.pytest_cache' --exclude 'dist' --exclude 'build' \
  --exclude 'agent-transcripts' --exclude '.cursor' --exclude '.env' \
  "$ROOT_DIR"/ "$PKG_DIR"/
tar -czf "$PKG_FILE" -C "$PKG_DIR" .

echo "Uploading to ${SSH_USER}@${PUBLIC_IP} ..."
scp -i "$SSH_KEY" -o StrictHostKeyChecking=accept-new \
  "$PKG_FILE" .env infra/vultr/remote-up.sh \
  "${SSH_USER}@${PUBLIC_IP}:/tmp/"

REMOTE_TGZ_NAME="$(basename "$PKG_FILE")"
ssh -i "$SSH_KEY" -o StrictHostKeyChecking=accept-new "${SSH_USER}@${PUBLIC_IP}" bash -s <<EOF
set -euo pipefail
sed -i 's/\r\$//' /tmp/remote-up.sh
chmod +x /tmp/remote-up.sh
mv -f /tmp/${REMOTE_TGZ_NAME} /tmp/trading-bot-package.tgz
rm -rf /opt/trading-bot/app
mkdir -p /opt/trading-bot/app
tar -xzf /tmp/trading-bot-package.tgz -C /opt/trading-bot/app
cp /tmp/.env /opt/trading-bot/app/.env
chmod 600 /opt/trading-bot/app/.env
rm -f /tmp/trading-bot-package.tgz /tmp/.env
export PUBLIC_HOST='${PUBLIC_IP}'
export WIPE_VOLUMES='${WIPE_VOLUMES}'
bash /tmp/remote-up.sh
EOF

echo ""
echo "Deploy complete."
echo "App URL:  http://${PUBLIC_IP}/"
echo "Health:   http://${PUBLIC_IP}/health"
echo "Angel One SmartAPI: register public IP ${PUBLIC_IP}"
[[ -n "$CREATED_ID" ]] && echo "InstanceId: ${CREATED_ID}"
echo "SSH: ssh -i ${SSH_KEY} ${SSH_USER}@${PUBLIC_IP}"
echo "AWS EC2 left running (not modified)."
