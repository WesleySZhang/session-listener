# One-time setup: venv + Python deps + capture helper + config.toml
$ErrorActionPreference = "Stop"
$root = Split-Path -Parent $PSScriptRoot
Set-Location $root

if (-not (Test-Path .venv)) { py -3.11 -m venv .venv }
.\.venv\Scripts\python -m pip install --upgrade pip
.\.venv\Scripts\python -m pip install -r requirements.txt

& "$PSScriptRoot\build_helper.ps1"

if (-not (Test-Path config.toml)) {
    Copy-Item config.example.toml config.toml
    Write-Host "Created config.toml - edit it to add your Discord client ID/secret (needed from Phase 3)."
}
