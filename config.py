"""Configuração vinda do ambiente (fly.toml [env] + secrets)."""
import logging
import os
from pathlib import Path

logging.basicConfig(format="%(asctime)s %(levelname)s %(name)s: %(message)s", level=logging.INFO)
logging.getLogger("httpx").setLevel(logging.WARNING)

TOKEN = os.environ.get("TELEGRAM_TOKEN", "")
ADMIN_ID = int(os.environ.get("ADMIN_CHAT_ID", "0"))
DATA_DIR = Path(os.environ.get("DATA_DIR", "/data"))

# Local Bot API Server (roda na mesma máquina, ver start.sh): libera arquivos de até 2 GB
LOCAL_API = bool(os.environ.get("TELEGRAM_API_ID") and os.environ.get("TELEGRAM_API_HASH"))
LOCAL_API_URL = os.environ.get("LOCAL_API_URL", "http://127.0.0.1:8081")
# envio: 50 MB na API pública, 2 GB no servidor local
MAX_BYTES = (1900 if LOCAL_API else 49) * 1024 * 1024
COOLDOWN = int(os.environ.get("COOLDOWN_SECONDS", "10"))  # intervalo mínimo entre links por usuário

# Ping externo (Healthchecks.io etc.): se parar de chegar, o serviço externo te avisa que o bot caiu
HEARTBEAT_URL = os.environ.get("HEARTBEAT_URL", "")
# Relatório semanal: dia da semana (0=segunda ... 6=domingo) e hora (horário de Brasília)
WEEKLY_REPORT_DAY = int(os.environ.get("WEEKLY_REPORT_DAY", "6"))
WEEKLY_REPORT_HOUR = int(os.environ.get("WEEKLY_REPORT_HOUR", "20"))
