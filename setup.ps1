# Prepara o ambiente de dev e roda os testes (PowerShell). Uso:  .\setup.ps1
$ErrorActionPreference = "Stop"
Set-Location $PSScriptRoot
if (-not (Test-Path .venv)) { Write-Host "🐍 Criando .venv…"; python -m venv .venv }
$py = ".\.venv\Scripts\python.exe"
Write-Host "📦 Instalando dependências…"
& $py -m pip install -q --upgrade pip
& $py -m pip install -q -r requirements-dev.txt
if (-not (Get-Command ffmpeg -ErrorAction SilentlyContinue)) {
    Write-Host "⚠️  ffmpeg não encontrado (teste de áudio pulado). Instala com: winget install Gyan.FFmpeg"
}
Write-Host "🔍 Lint…"; & $py -m pyflakes (Get-ChildItem *.py) (Get-ChildItem tests\*.py)
Write-Host "🧪 Testes…"; & $py -m pytest -q
Write-Host "`n✅ Pronto. Pra usar o ambiente: .\.venv\Scripts\Activate.ps1"
