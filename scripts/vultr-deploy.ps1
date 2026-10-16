# Deploy trading-bot to Vultr VPS via API + SSH + Docker Compose.
# Usage (from repo root, PowerShell):
#   $env:VULTR_API_KEY = "<token>"
#   .\scripts\vultr-deploy.ps1
# Optional:
#   .\scripts\vultr-deploy.ps1 -Region blr -Plan vc2-4c-8gb
#   .\scripts\vultr-deploy.ps1 -DeployOnly -ExistingIp 1.2.3.4
#   .\scripts\vultr-deploy.ps1 -ProvisionOnly
#   .\scripts\vultr-deploy.ps1 -Destroy -InstanceId <uuid>
#
# Never commits .env. Does not touch AWS resources.

param(
  [string]$Region = "blr",
  [string]$Plan = "vc2-4c-8gb",
  [string]$Label = "trading-bot",
  [string]$SshKeyPath = "",
  [string]$SshUser = "root",
  [string]$ApiKey = "",
  [string]$ExistingIp = "",
  [string]$InstanceId = "",
  [string]$OsNameMatch = "Ubuntu 24.04 x64",
  [switch]$ProvisionOnly,
  [switch]$DeployOnly,
  [switch]$Destroy,
  [switch]$WipeVolumes
)

$ErrorActionPreference = "Stop"
$Root = (Resolve-Path (Join-Path $PSScriptRoot "..")).Path
Set-Location $Root

function Get-VultrApiKey {
  if ($ApiKey) { return $ApiKey }
  if ($env:VULTR_API_KEY) { return $env:VULTR_API_KEY }
  return $null
}

function Invoke-VultrApi {
  param(
    [Parameter(Mandatory)][string]$Method,
    [Parameter(Mandatory)][string]$Path,
    [object]$Body = $null,
    [string]$Token
  )
  $headers = @{
    "Authorization" = "Bearer $Token"
    "Content-Type"  = "application/json"
  }
  $uri = "https://api.vultr.com/v2$Path"
  $params = @{
    Method  = $Method
    Uri     = $uri
    Headers = $headers
  }
  if ($null -ne $Body) {
    $params.Body = ($Body | ConvertTo-Json -Depth 8 -Compress)
  }
  return Invoke-RestMethod @params
}

function Resolve-SshPrivateKey {
  if ($SshKeyPath) {
    if (-not (Test-Path $SshKeyPath)) { throw "SSH key not found: $SshKeyPath" }
    return (Resolve-Path $SshKeyPath).Path
  }
  $candidates = @(
    (Join-Path $env:USERPROFILE ".ssh\id_ed25519"),
    (Join-Path $env:USERPROFILE ".ssh\id_rsa")
  )
  foreach ($c in $candidates) {
    if (Test-Path $c) { return $c }
  }
  throw "No SSH private key found. Pass -SshKeyPath or create ~/.ssh/id_ed25519"
}

function Get-SshPublicKeyPath {
  param([string]$PrivateKey)
  $pub = "$PrivateKey.pub"
  if (-not (Test-Path $pub)) {
    throw "Public key missing next to private key: $pub"
  }
  return $pub
}

function Wait-SshReady {
  param(
    [string]$Ip,
    [string]$User,
    [string]$Key,
    [int]$TimeoutSec = 300
  )
  $deadline = (Get-Date).AddSeconds($TimeoutSec)
  Write-Host "Waiting for SSH on ${User}@${Ip} ..."
  while ((Get-Date) -lt $deadline) {
    $prev = $ErrorActionPreference
    $ErrorActionPreference = "Continue"
    $null = & ssh -i $Key -o StrictHostKeyChecking=accept-new -o ConnectTimeout=5 -o BatchMode=yes "${User}@${Ip}" "echo ok" 2>$null
    $code = $LASTEXITCODE
    $ErrorActionPreference = $prev
    if ($code -eq 0) { return }
    Start-Sleep -Seconds 8
  }
  throw "SSH not ready within ${TimeoutSec}s for $Ip"
}

function New-DeployPackage {
  $PackageDir = Join-Path $env:TEMP "trading-bot-vultr-package"
  $PackageFile = Join-Path $env:TEMP "trading-bot-vultr-package.tgz"
  if (Test-Path $PackageDir) { Remove-Item -Recurse -Force $PackageDir }
  New-Item -ItemType Directory -Path $PackageDir | Out-Null

  $excludeDirs = @(".git", "node_modules", ".venv", "venv", "__pycache__", ".pytest_cache", "dist", "build", "agent-transcripts", ".cursor")
  $robocopyArgs = @($Root, $PackageDir, "/E", "/NFL", "/NDL", "/NJH", "/NJS", "/nc", "/ns", "/np")
  foreach ($d in $excludeDirs) {
    $robocopyArgs += "/XD"
    $robocopyArgs += $d
  }
  & robocopy @robocopyArgs | Out-Null
  if ($LASTEXITCODE -ge 8) { throw "robocopy failed with code $LASTEXITCODE" }

  $envPath = Join-Path $PackageDir ".env"
  if (Test-Path $envPath) { Remove-Item -Force $envPath }

  if (Test-Path $PackageFile) { Remove-Item -Force $PackageFile }
  Push-Location $PackageDir
  try {
    tar -czf $PackageFile *
  } finally {
    Pop-Location
  }
  return $PackageFile
}

function Ensure-VultrSshKey {
  param([string]$Token, [string]$PublicKeyPath, [string]$Name = "trading-bot-local")
  $pub = (Get-Content -Raw $PublicKeyPath).Trim()
  $existing = Invoke-VultrApi -Method GET -Path "/ssh-keys" -Token $Token
  foreach ($k in @($existing.ssh_keys)) {
    if ($k.ssh_key -eq $pub -or $k.name -eq $Name) {
      Write-Host "Using existing Vultr SSH key id=$($k.id) name=$($k.name)"
      return $k.id
    }
  }
  Write-Host "Uploading SSH public key to Vultr as '$Name' ..."
  $created = Invoke-VultrApi -Method POST -Path "/ssh-keys" -Token $Token -Body @{
    name    = $Name
    ssh_key = $pub
  }
  return $created.ssh_key.id
}

function Resolve-UbuntuOsId {
  param([string]$Token, [string]$Match)
  $osList = Invoke-VultrApi -Method GET -Path "/os" -Token $Token
  $hit = @($osList.os) | Where-Object {
    $_.name -like "*Ubuntu*24.04*" -and $_.arch -eq "x64" -and $_.family -eq "ubuntu"
  } | Select-Object -First 1
  if (-not $hit) {
    $hit = @($osList.os) | Where-Object { $_.name -like "*$Match*" } | Select-Object -First 1
  }
  if (-not $hit) { throw "Could not resolve Ubuntu OS id from Vultr /os (match='$Match')" }
  Write-Host "OS: $($hit.name) (id=$($hit.id))"
  return $hit.id
}

function Print-MissingCredsChecklist {
  Write-Host ""
  Write-Host "Vultr API credentials were NOT found on this machine."
  Write-Host "No instance was provisioned. Artifacts under infra/vultr/ and scripts/vultr-deploy.* are ready."
  Write-Host ""
  Write-Host "Provide these, then re-run .\scripts\vultr-deploy.ps1 :"
  Write-Host "  1. Vultr API token  ->  `$env:VULTR_API_KEY = '<token>'"
  Write-Host "     (Account → API → Enable API → Personal Access Token)"
  Write-Host "  2. SSH key pair     ->  -SshKeyPath path\to\id_ed25519  (with .pub sibling)"
  Write-Host "  3. Region / plan    ->  defaults: -Region blr -Plan vc2-4c-8gb (~`$40/mo)"
  Write-Host "  4. Repo .env        ->  JWT_SECRET, ENCRYPTION_KEY, Angel One ANGEL_* (never commit)"
  Write-Host "  5. After deploy     ->  register the printed public IP in Angel One SmartAPI"
  Write-Host ""
  Write-Host "Docs: infra/vultr/README.md"
  Write-Host "AWS app left untouched: http://16.192.115.204/"
}

# --- Destroy path ---
if ($Destroy) {
  $token = Get-VultrApiKey
  if (-not $token) { throw "Destroy requires VULTR_API_KEY / -ApiKey" }
  if (-not $InstanceId) { throw "Pass -InstanceId (Vultr instance UUID) to destroy" }
  Write-Host "Destroying Vultr instance $InstanceId ..."
  Invoke-VultrApi -Method DELETE -Path "/instances/$InstanceId" -Token $token | Out-Null
  Write-Host "Destroy requested. Confirm in Vultr console that the instance is gone."
  exit 0
}

# --- Credential gate for provision ---
$token = Get-VultrApiKey
$needApi = -not $DeployOnly
if ($needApi -and -not $token) {
  Print-MissingCredsChecklist
  exit 2
}

if (-not (Test-Path (Join-Path $Root ".env"))) {
  throw "Missing .env in repo root. Copy .env.example and set JWT_SECRET, ENCRYPTION_KEY, Angel One keys first."
}

$sshKey = $null
$publicIp = $ExistingIp
$createdInstanceId = $InstanceId

if (-not $DeployOnly) {
  $sshKey = Resolve-SshPrivateKey
  $pubPath = Get-SshPublicKeyPath -PrivateKey $sshKey
  $sshKeyId = Ensure-VultrSshKey -Token $token -PublicKeyPath $pubPath
  $osId = Resolve-UbuntuOsId -Token $token -Match $OsNameMatch

  $cloudInitPath = Join-Path $Root "infra\vultr\cloud-init.yaml"
  $userData = [Convert]::ToBase64String([System.Text.Encoding]::UTF8.GetBytes((Get-Content -Raw $cloudInitPath)))

  Write-Host "Creating Vultr instance label=$Label region=$Region plan=$Plan ..."
  $createBody = @{
    region   = $Region
    plan     = $Plan
    os_id    = [int]$osId
    label    = $Label
    hostname = $Label
    sshkey_id = @($sshKeyId)
    user_data = $userData
    backups  = "disabled"
    enable_ipv6 = $false
  }
  $created = Invoke-VultrApi -Method POST -Path "/instances" -Token $token -Body $createBody
  $createdInstanceId = $created.instance.id
  Write-Host "InstanceId=$createdInstanceId — waiting for active + public IP ..."

  $publicIp = $null
  for ($i = 0; $i -lt 60; $i++) {
    Start-Sleep -Seconds 10
    $inst = Invoke-VultrApi -Method GET -Path "/instances/$createdInstanceId" -Token $token
    $status = $inst.instance.status
    $power = $inst.instance.power_status
    $publicIp = $inst.instance.main_ip
    Write-Host "status=$status power=$power ip=$publicIp"
    if ($status -eq "active" -and $power -eq "running" -and $publicIp -and $publicIp -ne "0.0.0.0") {
      break
    }
  }
  if (-not $publicIp -or $publicIp -eq "0.0.0.0") {
    throw "Instance did not get a public IP. Check Vultr console for instance $createdInstanceId"
  }

  # Give cloud-init a head start for Docker install
  Start-Sleep -Seconds 20
  Wait-SshReady -Ip $publicIp -User $SshUser -Key $sshKey -TimeoutSec 420

  if ($ProvisionOnly) {
    Write-Host ""
    Write-Host "Provision complete (Compose not started)."
    Write-Host ("Public IP: {0}" -f $publicIp)
    Write-Host ("InstanceId: {0}" -f $createdInstanceId)
    Write-Host ("Next: .\scripts\vultr-deploy.ps1 -DeployOnly -ExistingIp {0}" -f $publicIp)
    Write-Host ("Angel One SmartAPI: register public IP {0}" -f $publicIp)
    exit 0
  }
} else {
  if (-not $publicIp) { throw "-DeployOnly requires -ExistingIp (Vultr public IPv4)" }
  $sshKey = Resolve-SshPrivateKey
  Wait-SshReady -Ip $publicIp -User $SshUser -Key $sshKey -TimeoutSec 120
}

# --- Package + upload + remote-up ---
Write-Host "Building deploy package (no .env) ..."
$packageFile = New-DeployPackage
$remoteUp = Join-Path $Root "infra\vultr\remote-up.sh"
$envFile = Join-Path $Root ".env"

$wipe = if ($WipeVolumes) { "1" } else { "0" }
$wrapperLocal = Join-Path $env:TEMP "trading-bot-vultr-remote-wrapper.sh"
$wrapperBody = @(
  "#!/bin/bash",
  "set -euo pipefail",
  "sed -i 's/\r`$//' /tmp/remote-up.sh",
  "chmod +x /tmp/remote-up.sh",
  "if [[ -f /tmp/trading-bot-vultr-package.tgz ]]; then mv -f /tmp/trading-bot-vultr-package.tgz /tmp/trading-bot-package.tgz; fi",
  "rm -rf /opt/trading-bot/app",
  "mkdir -p /opt/trading-bot/app",
  "tar -xzf /tmp/trading-bot-package.tgz -C /opt/trading-bot/app",
  "cp /tmp/.env /opt/trading-bot/app/.env",
  "chmod 600 /opt/trading-bot/app/.env",
  "rm -f /tmp/trading-bot-package.tgz /tmp/.env",
  "export PUBLIC_HOST='$publicIp'",
  "export WIPE_VOLUMES='$wipe'",
  "bash /tmp/remote-up.sh"
) -join "`n"
# Escape `$ for bash in sed line already handled; write UTF-8 no BOM
[System.IO.File]::WriteAllText($wrapperLocal, $wrapperBody + "`n", (New-Object System.Text.UTF8Encoding $false))

Write-Host "Uploading package + .env + scripts to ${SshUser}@${publicIp} ..."
& scp -i $sshKey -o StrictHostKeyChecking=accept-new `
  $packageFile `
  $envFile `
  $remoteUp `
  $wrapperLocal `
  "${SshUser}@${publicIp}:/tmp/"
if ($LASTEXITCODE -ne 0) { throw "scp failed (exit=$LASTEXITCODE)" }

Write-Host "Running remote Compose deploy (build can take several minutes) ..."
& ssh -i $sshKey -o StrictHostKeyChecking=accept-new "${SshUser}@${publicIp}" "sed -i 's/\r`$//' /tmp/trading-bot-vultr-remote-wrapper.sh; bash /tmp/trading-bot-vultr-remote-wrapper.sh"
if ($LASTEXITCODE -ne 0) { throw "Remote deploy failed (exit=$LASTEXITCODE)" }

Write-Host ""
Write-Host "Deploy complete."
Write-Host ("App URL:  http://{0}/" -f $publicIp)
Write-Host ("Health:   http://{0}/health" -f $publicIp)
Write-Host ("Angel One SmartAPI: register public IP {0}" -f $publicIp)
if ($createdInstanceId) {
  Write-Host ("InstanceId: {0}" -f $createdInstanceId)
}
Write-Host ('SSH: ssh -i {0} {1}@{2}' -f $sshKey, $SshUser, $publicIp)
Write-Host "AWS EC2 left running (not modified)."
