#!/usr/bin/env bash
# Prepara o ambiente de dev e roda os testes. Uso:  ./setup.sh   (ou: bash setup.sh)
# Funciona no Git Bash / MSYS2 (Windows), Linux e macOS.
set -euo pipefail
cd "$(dirname "$0")"

# Acha um Python que funciona de verdade (no Windows o "python3" costuma ser o atalho falso da Microsoft Store)
PY=""
for cand in python "py -3" python3; do
    if $cand -c "import sys; assert sys.version_info >= (3, 10)" >/dev/null 2>&1; then PY="$cand"; break; fi
done
[ -z "$PY" ] && { echo "❌ Python 3.10+ não encontrado"; exit 1; }
echo "🐍 Usando: $($PY --version)"

if [ ! -d .venv ]; then
    echo "🐍 Criando .venv…"
    $PY -m venv .venv
fi

# Windows usa Scripts/, Linux/macOS usa bin/
if [ -f .venv/Scripts/python.exe ]; then VPY=.venv/Scripts/python.exe; else VPY=.venv/bin/python; fi

echo "📦 Instalando dependências…"
"$VPY" -m pip install -q --upgrade pip
"$VPY" -m pip install -q -r requirements-dev.txt

if ! command -v ffmpeg >/dev/null 2>&1; then
    echo "⚠️  ffmpeg não encontrado: o teste de áudio vai ser pulado."
    echo "    Windows: winget install Gyan.FFmpeg   ·   macOS: brew install ffmpeg   ·   Linux: apt install ffmpeg"
fi
command -v fly >/dev/null 2>&1 || command -v flyctl >/dev/null 2>&1 || \
    echo "⚠️  flyctl não encontrado (só precisa pra deploy): https://fly.io/docs/flyctl/install/"

echo "🔍 Lint…"
"$VPY" -m pyflakes ./*.py tests/*.py
echo "🧪 Testes…"
"$VPY" -m pytest -q

echo
echo "✅ Pronto. Pra usar o ambiente:  source .venv/Scripts/activate  (Windows)  ou  source .venv/bin/activate"
