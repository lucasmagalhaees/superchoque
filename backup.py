"""Backup do /data (configurações, usuários, métricas, feeds) mandado pro admin no Telegram, e restauração.

Vai no backup: todos os .json + capas. NÃO vai: os áudios dos feeds (pesados) — esses estão nos
snapshots diários que o Fly já faz do volume (`fly volumes snapshots list <id>`)."""
import asyncio
import io
import json
import logging
import tarfile
import tempfile
from datetime import datetime, timedelta
from pathlib import Path

from config import ADMIN_ID, DATA_DIR

log = logging.getLogger("x-video-bot.backup")

BACKUP_HOUR = 4  # todo dia às 4h (Brasília)
PREFIX = "superchoque-backup-"


def make_backup() -> tuple[bytes, dict]:
    """tar.gz com os .json do /data (+ capas). Devolve (bytes, resumo)."""
    buf = io.BytesIO()
    summary = {"files": 0, "bytes": 0}
    with tarfile.open(fileobj=buf, mode="w:gz") as tar:
        for path in sorted(DATA_DIR.glob("*.json")):
            tar.add(path, arcname=path.name)
            summary["files"] += 1
            summary["bytes"] += path.stat().st_size
        covers = DATA_DIR / "covers"
        if covers.exists():
            for path in covers.glob("*.jpg"):
                tar.add(path, arcname=f"covers/{path.name}")
                summary["files"] += 1
    return buf.getvalue(), summary


def restore_backup(data: bytes) -> list[str]:
    """Restaura um backup por cima do /data. Só aceita .json na raiz e capas; valida o JSON antes."""
    restored = []
    with tempfile.TemporaryDirectory() as tmp, tarfile.open(fileobj=io.BytesIO(data), mode="r:gz") as tar:
        members = []
        for m in tar.getmembers():
            name = m.name
            ok_json = m.isfile() and "/" not in name and name.endswith(".json")
            ok_cover = m.isfile() and name.startswith("covers/") and name.count("/") == 1 and name.endswith(".jpg")
            if (ok_json or ok_cover) and ".." not in name:
                members.append(m)
        if not any(m.name == "users.json" for m in members):
            raise ValueError("isso não parece um backup do bot (falta users.json)")
        tar.extractall(tmp, members=members, filter="data")
        for m in members:
            src = Path(tmp) / m.name
            if m.name.endswith(".json"):
                json.loads(src.read_text())  # JSON inválido = não restaura nada desse arquivo
            dest = DATA_DIR / m.name
            dest.parent.mkdir(parents=True, exist_ok=True)
            dest.write_bytes(src.read_bytes())
            restored.append(m.name)
    reload_all()
    return restored


def reload_all() -> None:
    """Recarrega o que está em memória a partir do /data (sem reiniciar o bot)."""
    import downloader
    import jobq
    import podcast
    import stats
    import users
    fresh = users._load()
    for k in users.USERS:
        users.USERS[k].clear()
        users.USERS[k].update(fresh.get(k, {}))
    users.PERMS.clear()
    users.PERMS.update(users._load_perms())
    users.SETTINGS.clear()
    users.SETTINGS.update(users._load_settings())
    users.QUOTAS.clear()
    users.QUOTAS.update(users._load_key("quotas"))
    users.PREFS.clear()
    users.PREFS.update(users._load_key("prefs"))
    stats._load()
    podcast._load()
    downloader._cache_load()
    jobq._load()


async def send_backup(bot, reason: str = "diário") -> None:
    data, summary = await asyncio.to_thread(make_backup)
    stamp = datetime.now().strftime("%Y-%m-%d_%H%M")
    await bot.send_document(
        ADMIN_ID, document=data, filename=f"{PREFIX}{stamp}.tar.gz", disable_notification=True,
        caption=(f"💾 Backup {reason}: {summary['files']} arquivo(s).\n"
                 "Pra restaurar: responde esta mensagem com /restaurar."))


async def backup_loop(app) -> None:
    """Backup diário às BACKUP_HOUR (horário de Brasília)."""
    import stats
    while True:
        now = datetime.now(stats.TZ)
        target = now.replace(hour=BACKUP_HOUR, minute=0, second=0, microsecond=0)
        if target <= now:
            target += timedelta(days=1)
        await asyncio.sleep((target - now).total_seconds())
        try:
            await send_backup(app.bot)
        except Exception:
            log.exception("falha no backup diário")
        await asyncio.sleep(60)
