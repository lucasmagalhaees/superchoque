"""Ambiente de teste: dados num diretório temporário, sem token real."""
import os
import sys
import tempfile
from pathlib import Path

_tmp = tempfile.mkdtemp(prefix="superchoque_test_")
os.environ.update({
    "TELEGRAM_TOKEN": "123:test",
    "ADMIN_CHAT_ID": "1",
    "DATA_DIR": _tmp,
    "PUBLIC_URL": "https://example.test",
    "FEED_TTL_DAYS": "7",
    "SPAM_MAX_REQUESTS": "3",
})
os.environ.pop("TELEGRAM_API_ID", None)
sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

import pytest  # noqa: E402


@pytest.fixture
def data_dir() -> Path:
    return Path(_tmp)
