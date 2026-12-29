# Deploy the same codebase to both independent AWS stacks sequentially.
# Each stack keeps its own EC2, Elastic IP, SSM dotenv, and Docker volumes.
#
# Usage (from repo root, PowerShell):
#   .\scripts\aws-deploy-both.ps1
# Optional overrides are forwarded to both calls:
#   .\scripts\aws-deploy-both.ps1 -Region eu-north-1 -InstanceType m7i-flex.large

param(
  [string]$Region = "eu-north-1",
  [string]$InstanceType = "m7i-flex.large",
  [int]$VolumeSizeGiB = 80,
  [string]$AllowedSSHCidr = "127.0.0.1/32",
  [string[]]$StackNames = @("trading-bot", "trading-bot-b")
)

$ErrorActionPreference = "Stop"
$deployScript = Join-Path $PSScriptRoot "aws-deploy.ps1"

if (-not (Test-Path $deployScript)) {
  throw "Missing deploy script: $deployScript"
}

Write-Host "Deploying to $($StackNames.Count) stack(s): $($StackNames -join ', ')"
Write-Host "Region=$Region InstanceType=$InstanceType"

foreach ($name in $StackNames) {
  Write-Host ""
  Write-Host "======== Deploying stack: $name ========"
  & $deployScript `
    -Region $Region `
    -StackName $name `
    -InstanceType $InstanceType `
    -VolumeSizeGiB $VolumeSizeGiB `
    -AllowedSSHCidr $AllowedSSHCidr
  if ($LASTEXITCODE -ne 0) {
    throw "Deploy failed for stack $name (exit=$LASTEXITCODE)"
  }
  Write-Host "======== Finished stack: $name ========"
}

Write-Host ""
Write-Host "All stacks deployed."
Write-Host "Register EACH stack Elastic IP separately in Angel One SmartAPI."
