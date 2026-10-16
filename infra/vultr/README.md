# Vultr deployment (VPS + Docker Compose)

Lift-and-shift of the existing Compose stack onto a single Vultr Cloud Compute instance.
Unlike AWS (`infra/aws/`), there is **no CloudFormation** — provision a VPS, install Docker, run Compose.

Does **not** destroy or modify the current AWS EC2 app (`http://16.192.115.204/`).

## Why Vultr VPS + Compose

- Same multi-service stack as local/AWS (Postgres, Redis, websockets, Celery, scalping stream).
- Angel One SmartAPI needs a **stable public IPv4** registered in the developer portal.
- Bangalore (`blr`) keeps broker API latency lower than distant EU regions.

## Recommended plan

| Plan | Specs | Ballpark/mo (Regular Cloud Compute) | Notes |
|------|-------|-------------------------------------|--------|
| `vc2-2c-4gb` | 2 vCPU / 4 GB / 80 GB | ~$20 | DEPLOY.md minimum — tight for full stack |
| **`vc2-4c-8gb` (recommended)** | 4 vCPU / 8 GB / 160 GB | **~$40** | Headroom for builds + scalping worker (1.5 GB limit) |
| High Performance 4c/8GB | NVMe | ~$48 | Optional if you want faster disks |

Default script plan: **`vc2-4c-8gb`** in region **`blr`** (Bangalore).

## Prerequisites (you must provide)

1. **Vultr API token** — Account → API → Enable API → Personal Access Token  
   Set as env var: `$env:VULTR_API_KEY = "…"` (never commit).
2. **SSH key pair** — public key uploaded to Vultr (script can upload) or path to private key for deploy.
3. **Repo `.env`** with production secrets (`JWT_SECRET`, `ENCRYPTION_KEY`, Angel One `ANGEL_*`). Never commit `.env`.
4. After first boot: register the Vultr **public IPv4** in Angel One SmartAPI IP allowlist.

## Quick start (automated)

From the repo root (PowerShell):

```powershell
$env:VULTR_API_KEY = "<your-vultr-api-token>"
.\scripts\vultr-deploy.ps1
```

Optional:

```powershell
.\scripts\vultr-deploy.ps1 -Region blr -Plan vc2-4c-8gb -Label trading-bot
.\scripts\vultr-deploy.ps1 -DeployOnly -ExistingIp 1.2.3.4   # redeploy to an existing VPS
.\scripts\vultr-deploy.ps1 -ProvisionOnly                    # create VPS only; skip Compose
```

What the script does:

1. Packages source tarball (**without** `.env`)
2. Creates a Vultr instance (Ubuntu + cloud-init Docker install) if not `-DeployOnly`
3. Waits for SSH, uploads package + `.env` + `remote-up.sh` over SCP
4. Runs Compose: `docker-compose.yml` + `docker-compose.prod.yml` + `docker-compose.vultr.yml`
5. Prints public URL and Angel One IP reminder

Bash equivalent (Linux/macOS or Git Bash):

```bash
export VULTR_API_KEY=...
./scripts/vultr-deploy.sh
```

## Manual path (no API automation)

1. Create Ubuntu 24.04 VPS in Vultr console (`vc2-4c-8gb`, region `blr`, attach your SSH key).
2. Note the public IPv4.
3. SSH in and install Docker: `curl -fsSL https://get.docker.com | sh`
4. From your workstation:

```powershell
.\scripts\vultr-deploy.ps1 -DeployOnly -ExistingIp <PUBLIC_IP> -SshKeyPath $env:USERPROFILE\.ssh\id_ed25519
```

Or manually:

```bash
scp -i ~/.ssh/id_ed25519 package.tgz .env infra/vultr/remote-up.sh root@IP:/tmp/
ssh root@IP 'bash /tmp/remote-up.sh'   # after extracting package; see remote-up.sh header
```

## After deploy

1. Open `http://<PUBLIC_IP>/` and `http://<PUBLIC_IP>/health`
2. **Angel One SmartAPI**: register `<PUBLIC_IP>` (and set `ANGEL_CLIENT_PUBLIC_IP` — remote-up does this)
3. Change default admin password; keep `ALLOW_PUBLIC_REGISTRATION=false`
4. Prefer firewall: SSH + 80/443 only (cloud-init enables UFW)

SSH:

```bash
ssh -i ~/.ssh/id_ed25519 root@<PUBLIC_IP>
cd /opt/trading-bot/app
docker compose -f docker-compose.yml -f docker-compose.prod.yml -f docker-compose.vultr.yml logs -f
```

## Differences vs AWS

| | AWS (`infra/aws`) | Vultr (`infra/vultr`) |
|--|-------------------|----------------------|
| Provisioning | CloudFormation + EIP | Vultr API / console VPS |
| Secrets delivery | SSM SecureString | SCP `.env` to host |
| Package delivery | S3 | SCP tarball |
| Remote exec | SSM Run Command | SSH |
| Compose overlay | `docker-compose.aws.yml` | `docker-compose.vultr.yml` |

## Teardown

Vultr console → destroy instance, **or**:

```powershell
.\scripts\vultr-deploy.ps1 -Destroy -InstanceId <uuid>
```

Do not delete the AWS stack unless you explicitly intend to.
