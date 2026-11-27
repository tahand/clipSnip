# Builds dist\ClipSnip\ClipSnip.exe (with source\ and target\ folders alongside it).
# (Native tools log to stderr, so check exit codes rather than using ErrorActionPreference=Stop.)
Set-Location $PSScriptRoot

if (-not (Test-Path .venv)) { python -m venv .venv }
.\.venv\Scripts\python -m pip install --quiet --upgrade pip
.\.venv\Scripts\python -m pip install --quiet -r requirements.txt pyinstaller
if ($LASTEXITCODE -ne 0) { throw "Dependency install failed" }

.\.venv\Scripts\python -m PyInstaller --noconfirm --clean ClipSnip.spec
if ($LASTEXITCODE -ne 0) { throw "PyInstaller failed" }

New-Item -ItemType Directory -Force dist\ClipSnip\source, dist\ClipSnip\target | Out-Null
Write-Host "`nBuilt: $PSScriptRoot\dist\ClipSnip\ClipSnip.exe"
