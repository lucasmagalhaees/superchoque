"""Feed RSS privado: o usuário manda um áudio pro bot e ele aparece no app de podcast."""
import asyncio
import hashlib
import json
import logging
import os
import re
import secrets
import shutil
import subprocess
import tempfile
import time
import uuid
from datetime import datetime, timezone
from email.utils import format_datetime
from pathlib import Path
from xml.sax.saxutils import escape

from aiohttp import web
from telegram import Update
from telegram.ext import ContextTypes

import jobq
import stats

log = logging.getLogger("x-video-bot.podcast")

DATA_DIR = Path(os.environ.get("DATA_DIR", "/data"))
MEDIA_DIR = DATA_DIR / "podcast"
STATE_FILE = DATA_DIR / "podcast.json"
PUBLIC_URL = os.environ.get("PUBLIC_URL", "").rstrip("/")
DEFAULT_TTL = float(os.environ.get("FEED_TTL_DAYS", "7"))  # 0 = nunca expira (padrão; o /admin muda)
LOCK_MINUTES = float(os.environ.get("FEED_LOCK_MINUTES", "15"))  # janela do "1 dispositivo por vez"
MAX_EPISODES = int(os.environ.get("FEED_MAX_EPISODES", "30"))  # por usuário
LOCAL_API = bool(os.environ.get("TELEGRAM_API_ID") and os.environ.get("TELEGRAM_API_HASH"))
# download: 20 MB na API pública, 2 GB no Local Bot API Server
MAX_DOWNLOAD = (2000 if LOCAL_API else 20) * 1024 * 1024
PART_MINUTES = float(os.environ.get("FEED_PART_MINUTES", "0"))  # padrão; o admin troca no /admin → 🎧 Feeds
CUT_OPTIONS = [(0, "Inteiro"), (30, "30 min"), (60, "60 min"), (90, "90 min")]


def part_minutes() -> float:
    """Tamanho das partes (0 = não corta). Vale na hora, sem deploy."""
    import users
    v = users.SETTINGS.get("part_minutes")
    return PART_MINUTES if v is None else float(v)


def set_part_minutes(m: float) -> None:
    import users
    users.SETTINGS["part_minutes"] = m
    users._save()
# Recodifica pra MP3 leve (voz não precisa de 192 kbps): arquivo ~3x menor, começa a tocar bem mais rápido.
# "0" = mantém o original.
FEED_BITRATE = os.environ.get("FEED_BITRATE", "64k")
FEED_CHANNELS = os.environ.get("FEED_CHANNELS", "1")  # 1 = mono (voz), 2 = estéreo
_TRANSCODE_SEM = asyncio.Semaphore(1)  # 1 recodificação por vez (CPU pequena)
PORT = int(os.environ.get("PORT", "8080"))

EXT_BY_MIME = {
    "audio/mpeg": "mp3", "audio/mp3": "mp3", "audio/mp4": "m4a", "audio/x-m4a": "m4a",
    "audio/aac": "aac", "audio/ogg": "ogg", "audio/opus": "opus", "audio/wav": "wav",
    "audio/x-wav": "wav", "audio/flac": "flac",
}
MIME_BY_EXT = {v: k for k, v in EXT_BY_MIME.items()} | {"mp3": "audio/mpeg", "m4a": "audio/mp4"}

# estado: {"tokens": {uid: token}, "episodes": {uid: [ {id, title, file, mime, size, duration, ts} ]}}
_state: dict = {"tokens": {}, "episodes": {}}


def _load() -> None:
    global _state
    try:
        _state = json.loads(STATE_FILE.read_text())
    except FileNotFoundError:
        pass
    _state.setdefault("tokens", {})
    _state.setdefault("episodes", {})
    _state.setdefault("settings", {})


# ---------------------------------------------------------------- configurações (mudam pelo /admin)

# Por usuário: _state["user_settings"][uid] = {"ttl_days": .., "single_device": ..}
# Sem configuração própria, vale o padrão global (_state["settings"] ou o fly.toml).

def _us(uid) -> dict:
    return _state.setdefault("user_settings", {}).setdefault(str(uid), {})


def ttl_days(uid) -> float:
    if is_series(uid):
        return 0.0  # série não some
    default = _state.get("settings", {}).get("ttl_days", DEFAULT_TTL)
    us = _state.get("user_settings", {})
    own = us.get(str(owner_of(uid)), {}).get("ttl_days", default)  # feed extra herda do dono
    return float(us.get(str(uid), {}).get("ttl_days", own))


def set_ttl_days(uid, days: float) -> None:
    _us(uid)["ttl_days"] = days
    _save()
    cleanup()


def single_device(uid) -> bool:
    if is_public(uid):
        return False  # público: quem limita é a "pilha" de espectadores
    default = _state.get("settings", {}).get("single_device", False)
    us = _state.get("user_settings", {})
    own = us.get(str(owner_of(uid)), {}).get("single_device", default)
    return bool(us.get(str(uid), {}).get("single_device", own))


def toggle_single_device(uid) -> bool:
    _us(uid)["single_device"] = not single_device(uid)
    _save()
    return single_device(uid)


# ---------------------------------------------------------------- vários feeds por pessoa
# Chave do feed: "<uid>" = feed principal (o de sempre); "<uid>.<id>" = feeds extras.
# _state["feeds"][chave] = {"name", "kind": "podcast"|"series", "season", "created"}
# _state["active"][uid] = chave do feed onde caem os áudios/vídeos que a pessoa manda.
SERIES_MAX_EPISODES = int(os.environ.get("SERIES_MAX_EPISODES", "500"))


def owner_of(key) -> int:
    return int(str(key).split(".", 1)[0])


def feed_meta(key) -> dict:
    return _state.setdefault("feeds", {}).get(str(key), {})


def is_series(key) -> bool:
    return feed_meta(key).get("kind") == "series"


def feed_name(key) -> str:
    name = feed_meta(key).get("name")
    if name:
        return name
    owner = _state.get("owners", {}).get(str(owner_of(key)))
    return f"Feed de {owner}" if owner else "Meu feed"


def user_feeds(uid) -> list[str]:
    """Principal primeiro, depois os extras na ordem de criação."""
    uid = str(uid)
    extra = sorted((k for k in _state.setdefault("feeds", {}) if k.startswith(uid + ".")),
                   key=lambda k: _state["feeds"][k].get("created", 0))
    return [uid] + extra


def create_feed(uid, name: str, kind: str = "podcast") -> str:
    key = f"{uid}.{uuid.uuid4().hex[:6]}"
    _state.setdefault("feeds", {})[key] = {"name": name.strip()[:80], "kind": kind, "season": 1,
                                           "created": time.time()}
    _state.setdefault("active", {})[str(uid)] = key
    _save()
    return key


def rename_feed(key, name: str) -> None:
    _state.setdefault("feeds", {}).setdefault(str(key), {})["name"] = name.strip()[:80]
    _save()


def delete_feed(key) -> bool:
    key = str(key)
    if "." not in key:  # o principal não apaga (só limpa)
        return False
    clear_feed(key)
    _state.get("feeds", {}).pop(key, None)
    _state["tokens"].pop(key, None)
    _state.get("user_settings", {}).pop(key, None)
    shutil.rmtree(MEDIA_DIR / key, ignore_errors=True)
    (USER_COVERS_DIR / f"{key}.jpg").unlink(missing_ok=True)
    act = _state.setdefault("active", {})
    if act.get(str(owner_of(key))) == key:
        act.pop(str(owner_of(key)))
    _save()
    return True


def active_feed(uid) -> str:
    key = _state.get("active", {}).get(str(uid))
    return key if key and key in user_feeds(uid) else str(uid)


def set_active(uid, key) -> None:
    if str(key) in user_feeds(uid):
        _state.setdefault("active", {})[str(uid)] = str(key)
        _save()


def season(key) -> int:
    return int(feed_meta(key).get("season", 1))


def set_season(key, n: int) -> None:
    _state.setdefault("feeds", {}).setdefault(str(key), {})["season"] = max(1, int(n))
    _save()


def next_episode_number(key, s: int) -> int:
    return 1 + max((e.get("episode", 0) for e in _state["episodes"].get(str(key), []) if e.get("season") == s),
                   default=0)


def feed_info(uid) -> dict:
    eps = _state["episodes"].get(str(uid), [])
    return {"count": len(eps), "bytes": sum(e.get("size", 0) for e in eps)}


def _save() -> None:
    STATE_FILE.parent.mkdir(parents=True, exist_ok=True)
    tmp = STATE_FILE.with_suffix(".tmp")
    tmp.write_text(json.dumps(_state, ensure_ascii=False, indent=1))
    tmp.replace(STATE_FILE)


def _token(uid: int) -> str:
    key = str(uid)
    if key not in _state["tokens"]:
        _state["tokens"][key] = secrets.token_urlsafe(18)
        _save()
    return _state["tokens"][key]


def _uid_by_token(token: str) -> str | None:
    for uid, t in _state["tokens"].items():
        if secrets.compare_digest(t, token):
            return uid
    return None


def feed_url(uid: int) -> str:
    return f"{PUBLIC_URL}/feed/{_token(uid)}.xml"


def watch_url(key) -> str:
    """Página pra assistir/ouvir no navegador (mesmo token do feed)."""
    return f"{PUBLIC_URL}/v/{_token(key)}"


def nice_url(key) -> str:
    """Link bonito pra assistir: /s/<nome> (pública) ou /tv/<chave>/<nome>."""
    try:
        import tv
        return tv.series_url(key)
    except Exception:
        return watch_url(key)


def _delete_episode(uid: str, ep: dict) -> None:
    (MEDIA_DIR / uid / ep["file"]).unlink(missing_ok=True)
    (MEDIA_DIR / uid / f"{ep['id']}.jpg").unlink(missing_ok=True)
    transcript_path(uid, ep["id"]).unlink(missing_ok=True)


def transcript_path(uid, ep_id: str) -> Path:
    return MEDIA_DIR / str(uid) / f"{ep_id}.txt"


def get_transcript(uid, ep_id: str) -> str | None:
    p = transcript_path(uid, ep_id)
    return p.read_text() if p.exists() else None


def cleanup() -> int:
    """Apaga episódios vencidos (prazo de cada usuário). Devolve quantos apagou."""
    removed = 0
    for uid, eps in _state["episodes"].items():
        ttl = ttl_days(uid)
        if ttl <= 0:
            continue
        cutoff = time.time() - ttl * 86400
        keep = []
        for ep in eps:
            if ep["ts"] < cutoff and not ep.get("pinned"):
                _delete_episode(uid, ep)
                removed += 1
            else:
                keep.append(ep)
        _state["episodes"][uid] = keep
    if removed:
        _save()
        log.info("limpeza: %d episódio(s) vencido(s) apagado(s)", removed)
    return removed


def _ttl_txt(uid) -> str:
    t = ttl_days(uid)
    return "fica até sair pelo limite de episódios" if t <= 0 else f"some em {t:g} dias"


def _find_dup(uid: str, key: str, value: str) -> dict | None:
    return next((e for e in _state["episodes"].get(uid, []) if e.get(key) == value), None)


def _sha256(path: Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as f:
        for chunk in iter(lambda: f.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


def _dup_msg(ep: dict) -> str:
    title = ep["title"].split(" (parte ")[0]
    return f"♻️ Esse áudio já tá no seu feed: “{title[:80]}”. Não adicionei de novo."


def _clean_filename(name: str) -> str:
    base = name.rsplit(".", 1)[0] if "." in name else name
    base = re.sub(r"[_]+", " ", base)
    return re.sub(r"\s+", " ", base).strip()


def read_tags(path: Path) -> dict:
    """Lê as tags do arquivo (ID3 do MP3, tags do M4A/OGG...): título, artista, álbum."""
    try:
        import mutagen
        f = mutagen.File(path, easy=True)
    except Exception:
        return {}
    if not f or not f.tags:
        return {}
    first = lambda k: (f.tags.get(k) or [""])[0].strip()
    return {"title": first("title"), "artist": first("artist"), "album": first("album")}


def pick_title(caption: str | None, tags: dict, file_name: str, tg_title: str | None) -> str:
    """Ordem: título da tag do arquivo > nome do arquivo > legenda da mensagem > data.
    (A legenda só entra quando o áudio não tem tag nem nome, ex.: voice.)"""
    return (
        tags.get("title")
        or (tg_title or "").strip()
        or _clean_filename(file_name)
        or (caption or "").strip()
        or datetime.now(timezone.utc).astimezone().strftime("Áudio de %d/%m %H:%M")
    )


def probe_duration(path: Path) -> float:
    out = subprocess.run(
        ["ffprobe", "-v", "error", "-show_entries", "format=duration", "-of", "csv=p=0", str(path)],
        capture_output=True, text=True,
    )
    try:
        return float(out.stdout.strip())
    except ValueError:
        return 0.0


def optimize_audio(src: Path, workdir: Path, progress=None) -> Path:
    """MP3 leve, sem capa embutida (capa no começo do arquivo atrasa o play) e com cabeçalho no início.
    progress(frac) é chamado com 0..1 enquanto roda (de outra thread)."""
    out = workdir / "optimized.mp3"
    total = probe_duration(src) or 0
    cmd = ["ffmpeg", "-v", "error", "-nostats", "-progress", "pipe:1", "-y", "-i", str(src),
           "-map", "0:a:0", "-vn", "-c:a", "libmp3lame", "-b:a", FEED_BITRATE,
           "-compression_level", "7",  # encoder mais rápido (CPU shared do Fly é limitada)
           "-ac", FEED_CHANNELS, "-ar", "44100", "-map_metadata", "-1", "-write_xing", "1", str(out)]
    proc = subprocess.Popen(cmd, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)
    for line in proc.stdout:
        if progress and total and line.startswith("out_time_us="):
            try:
                progress(min(1.0, int(line.split("=")[1]) / 1e6 / total))
            except ValueError:
                pass
    err = proc.stderr.read()
    if proc.wait() != 0:
        raise RuntimeError(f"ffmpeg falhou: {err[-300:]}")
    return out


def bar(frac: float, width: int = 12) -> str:
    n = int(round(frac * width))
    return "▓" * n + "░" * (width - n) + f" {frac * 100:.0f}%"


async def run_with_progress(fn, render, edit, interval: float = 3.0):
    """Roda fn(progress_cb) numa thread e atualiza a mensagem (edit) a cada `interval` s
    com render(frac). Telegram limita edições, por isso não é a cada %."""
    state = {"frac": 0.0}
    loop = asyncio.get_running_loop()
    task = loop.run_in_executor(None, fn, lambda f: state.__setitem__("frac", f))
    last = None
    while not task.done():
        await asyncio.sleep(interval)
        text = render(state["frac"])
        if text != last and edit:
            try:
                await edit(text)
                last = text
            except Exception:
                pass
    return await task


def split_audio(src: Path, workdir: Path, ext: str) -> list[Path]:
    """Corta em partes de PART_MINUTES sem recodificar (rápido e sem perder qualidade).
    Só corta se passar de 1,25x o tamanho da parte, pra não sobrar um pedacinho no fim."""
    dur = probe_duration(src)
    part = part_minutes() * 60
    if part <= 0 or dur <= part * 1.25:
        return [src]
    pattern = workdir / f"part_%03d.{ext}"
    subprocess.run(
        ["ffmpeg", "-v", "error", "-y", "-i", str(src), "-map", "0:a", "-c", "copy",
         "-f", "segment", "-segment_time", str(int(part)), "-reset_timestamps", "1", str(pattern)],
        check=True, capture_output=True,
    )
    parts = sorted(workdir.glob(f"part_*.{ext}"))
    return [p for p in parts if p.stat().st_size > 0] or [src]


# ---------------------------------------------------------------- Telegram

def set_owner(uid: str, user) -> None:
    """Nome do feed = @ de quem mandou (ou o nome, se não tiver @). Atualiza a capa se mudou."""
    owner = f"@{user.username}" if getattr(user, "username", None) else (getattr(user, "full_name", "") or uid)
    if _state.setdefault("owners", {}).get(uid) != owner or not (USER_COVERS_DIR / f"{uid}.jpg").exists():
        _state["owners"][uid] = owner
        _save()
        try:
            asyncio.get_running_loop().create_task(refresh_user_cover(uid))
        except RuntimeError:
            pass


async def on_audio(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    import users
    msg = update.message
    media = msg.audio or msg.voice or msg.document
    uid = str(update.effective_user.id)
    if not users.can(update.effective_user.id, "audio"):
        await msg.reply_text("🔒 Você não tem permissão pra mandar podcasts.")
        return
    blocked = users.quota_block(update.effective_user.id)
    if blocked:
        await msg.reply_text(blocked)
        return
    reason = stats.hit(update.effective_user.id)
    if reason and update.effective_user.id != users.ADMIN_ID:
        alert = context.application.bot_data.get("alert_spam") if context else None
        if alert:
            await alert(context, update.effective_user, reason)

    if media.file_size and media.file_size > MAX_DOWNLOAD:
        mb = media.file_size / 1024 / 1024
        await msg.reply_text(
            f"😕 Esse áudio tem {mb:.0f} MB e o limite do bot é {MAX_DOWNLOAD // 1024 // 1024} MB."
            + ("" if LOCAL_API else "\nDica: converte pra MP3 mono 32 kbps (cabe ~1h20) e manda de novo.")
        )
        return

    key = active_feed(uid)
    if is_series(key):  # série é de vídeo: áudio cai no feed principal
        key = uid
    mime = getattr(media, "mime_type", None) or "audio/mpeg"
    name = getattr(media, "file_name", None) or ""
    ext = EXT_BY_MIME.get(mime) or (name.rsplit(".", 1)[-1].lower() if "." in name else "mp3")
    mime = MIME_BY_EXT.get(ext, mime)
    set_owner(uid, update.effective_user)

    # repetido? 1º pelo id único do arquivo no Telegram (pega encaminhamento), sem nem baixar
    unique = getattr(media, "file_unique_id", None)
    dup = unique and _find_dup(key, "src", unique)
    if dup:
        await msg.reply_text(_dup_msg(dup))
        return

    status = await msg.reply_text("🎧 Baixando…")
    payload = {"uid": key, "chat_id": msg.chat_id, "status_id": status.message_id, "file_id": media.file_id,
               "unique": unique, "ext": ext, "mime": mime, "name": name, "caption": msg.caption,
               "tg_title": getattr(media, "title", None), "duration": getattr(media, "duration", 0) or 0}
    await jobq.run("podcast_tg", context.bot, payload)


async def _job_podcast_tg(bot, p: dict, resumed: bool) -> None:
    """Baixa o áudio do Telegram e põe no feed. Retomável: o file_id continua valendo depois do deploy."""
    async def edit(text, **kw):
        try:
            await bot.edit_message_text(text, chat_id=p["chat_id"], message_id=p["status_id"], **kw)
        except Exception:
            pass
    if resumed:
        await edit("♻️ O bot reiniciou no meio; retomando esse áudio…")
    workdir = Path(tempfile.mkdtemp(prefix="pod_"))
    src = workdir / f"original.{p['ext']}"
    try:
        tg_file = await bot.get_file(p["file_id"], read_timeout=600)
        await tg_file.download_to_drive(src, read_timeout=600)
        if LOCAL_API and tg_file.file_path and Path(tg_file.file_path).is_absolute():
            Path(tg_file.file_path).unlink(missing_ok=True)  # cópia do servidor local, não precisa mais
        tags = await asyncio.to_thread(read_tags, src)
        title = pick_title(p.get("caption"), tags, p.get("name") or "", p.get("tg_title"))
        text = await ingest(p["uid"], src, workdir, p["ext"], p["mime"], title, edit,
                            unique=p.get("unique"), duration=p.get("duration") or 0)
        await edit(text, disable_web_page_preview=True)
    except Exception:
        log.exception("falha ao processar áudio de %s", p["uid"])
        await edit("❌ Não consegui processar esse áudio.")
    finally:
        shutil.rmtree(workdir, ignore_errors=True)


async def ingest(uid: str, src: Path, workdir: Path, ext: str, mime: str, title: str, edit,
                 unique: str | None = None, duration: int = 0) -> str:
    """Põe um arquivo de áudio no feed: checa repetido, otimiza, corta em partes, salva.
    edit(texto) atualiza a mensagem de status. Devolve o texto final pra mostrar."""
    uid = str(uid)
    # repetido pelo conteúdo (pega o mesmo arquivo reenviado do zero)
    sha = await asyncio.to_thread(_sha256, src)
    dup = _find_dup(uid, "sha", sha)
    if dup:
        return _dup_msg(dup)
    if FEED_BITRATE != "0":
        if _TRANSCODE_SEM.locked():
            await edit(f"⏳ Na fila pra otimizar “{title[:60]}”…")
        async with _TRANSCODE_SEM:
            head = f"⚙️ Otimizando “{title[:60]}” pra tocar rápido…"
            await edit(f"{head}\n{bar(0)}")
            src_in = src
            src = await run_with_progress(
                lambda cb: optimize_audio(src_in, workdir, cb), lambda f: f"{head}\n{bar(f)}", edit)
        ext, mime = "mp3", "audio/mpeg"
    await edit(f"✂️ Preparando “{title[:60]}”…")
    parts = await asyncio.to_thread(split_audio, src, workdir, ext)

    eps = _state["episodes"].setdefault(uid, [])
    base_ts = time.time()
    total = len(parts)
    for i, part in enumerate(parts, 1):
        ep_id = uuid.uuid4().hex[:12]
        dest = MEDIA_DIR / uid / f"{ep_id}.{ext}"
        dest.parent.mkdir(parents=True, exist_ok=True)
        shutil.move(str(part), dest)
        dur = duration
        if total > 1 or not dur:
            dur = int(await asyncio.to_thread(probe_duration, dest))
        eps.append({
            "id": ep_id,
            "title": (f"{title[:180]} (parte {i}/{total})" if total > 1 else title[:200]),
            "file": dest.name, "mime": mime, "size": dest.stat().st_size, "duration": dur,
            # parte 1 com a data mais antiga: no app a ordem fica certinha
            "ts": base_ts + i,
            "src": unique, "sha": sha,  # pra detectar repetido
            "opt": FEED_BITRATE != "0",
        })
    stats.record(owner_of(uid), "audio", sum(e["size"] for e in eps[-total:]))
    new_ids = [e["id"] for e in eps[-total:]]
    prune(uid)
    _save()
    schedule_summaries(uid, new_ids)

    where = "no seu feed" if "." not in uid else f"em “{feed_name(uid)}”"
    text = f"✅ “{title[:80]}” tá {where} ({_ttl_txt(uid)})."
    if total > 1:
        text = f"✅ “{title[:80]}” entrou {where} em {total} partes de ~{part_minutes():g} min ({_ttl_txt(uid)})."
    # link do feed sempre junto
    text += f"\n\n🎧 {feed_name(uid)}: {feed_url(uid)}"
    if len(eps) == total:  # primeira vez: explica como assinar
        text += ("\n\nAdiciona esse link no app de podcast (uma vez só). Overcast/Pocket Casts: "
                 "“adicionar por URL”. Apple Podcasts: Biblioteca → … → Seguir por URL.")
    return text


async def cmd_feed_clear(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    n = clear_feed(update.effective_user.id)
    await update.message.reply_text(f"🗑️ Feed limpo ({n} episódio(s) apagado(s)). O link continua o mesmo.")


async def cmd_feed_new(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    url = reset_token(update.effective_user.id)
    await update.message.reply_text(
        f"🔑 Link novo (o antigo parou de funcionar):\n{url}\n\nTroca no app de podcast.",
        disable_web_page_preview=True,
    )


# ---------------------------------------------------------------- HTTP

def _cover_tag(uid: str, token: str, title: str) -> str:
    """Capa do feed: foto do Telegram da pessoa; se não tiver (ou for privada), a foto do bot."""
    ucov = cover_path(uid)
    if ucov:
        url = f"{PUBLIC_URL}/cover/{token}.jpg?v={int(ucov.stat().st_mtime)}"
    elif COVER_FILE.exists():
        url = f"{PUBLIC_URL}/cover.jpg?v={_cover_version}"
    else:
        return ""
    return (f"<itunes:image href=\"{escape(url)}\"/>"
            f"<image><url>{escape(url)}</url><title>{escape(title)}</title>"
            f"<link>{escape(PUBLIC_URL)}</link></image>")


def _summary_text(ep: dict) -> str:
    s = ep.get("summary") or {}
    out = s.get("resumo", "")
    if s.get("capitulos"):
        out += "\n\n" + "\n".join(f"{c.get('inicio', '')} {c.get('titulo', '')}".strip() for c in s["capitulos"])
    return out


def _rss(uid: str, token: str, owner: str) -> str:
    title = feed_name(uid)
    series = is_series(uid)
    items = []
    for ep in reversed(_state["episodes"].get(uid, [])):
        url = f"{PUBLIC_URL}/media/{token}/{ep['file']}"
        pub = format_datetime(datetime.fromtimestamp(ep["ts"], timezone.utc))
        dur = int(ep.get("duration") or 0)
        items.append(
            "<item>"
            f"<title>{escape(ep['title'])}</title>"
            f"<guid isPermaLink=\"false\">{ep['id']}</guid>"
            f"<pubDate>{pub}</pubDate>"
            f"<enclosure url=\"{escape(url)}\" length=\"{ep['size']}\" type=\"{ep['mime']}\"/>"
            + (f"<itunes:duration>{dur}</itunes:duration>" if dur else "")
            + (f'<itunes:image href="{PUBLIC_URL}/thumb/{token}/{ep["id"]}.jpg"/>'
               if ep.get("mime", "").startswith("video") else "")
            + (f"<itunes:season>{ep['season']}</itunes:season><itunes:episode>{ep['episode']}</itunes:episode>"
               "<itunes:episodeType>full</itunes:episodeType>" if series and ep.get("episode") else "")
            + (f"<description>{escape(_summary_text(ep))}</description>"
               f"<itunes:summary>{escape(_summary_text(ep))}</itunes:summary>" if ep.get("summary") else "")
            + "</item>"
        )
    return (
        '<?xml version="1.0" encoding="UTF-8"?>\n'
        '<rss version="2.0" xmlns:itunes="http://www.itunes.com/dtds/podcast-1.0.dtd">'
        "<channel>"
        f"<title>{escape(title)}</title>"
        f"<link>{escape(PUBLIC_URL)}</link>"
        + (f"<description>Série “{escape(title)}” (feed privado).</description><itunes:type>serial</itunes:type>"
           if series else
           f"<description>Áudios que {escape(owner)} mandou pro bot no Telegram (feed privado).</description>")
        +
        "<language>pt-br</language>"
        f"<itunes:author>{escape(owner)}</itunes:author>"
        + _cover_tag(uid, token, title)
        + 
        "<itunes:block>Yes</itunes:block>"
        + "".join(items)
        + "</channel></rss>"
    )


def _wants_html(request) -> bool:
    """Navegador pede text/html primeiro; app de podcast pede rss/xml ou */*. ?rss força o XML."""
    if "rss" in request.query:
        return False
    accept = request.headers.get("Accept", "")
    return accept.startswith("text/html") or ("text/html" in accept and "xml" not in accept.split(",")[0])


async def http_feed(request: web.Request) -> web.Response:
    token = request.match_info["token"]
    uid = _uid_by_token(token)
    if not uid:
        raise web.HTTPNotFound()
    if _wants_html(request):  # abriu o link no navegador: mostra a página de assistir, não o XML
        return await http_watch(request)
    return web.Response(
        text=_rss(uid, token, _state.get("owners", {}).get(str(owner_of(uid))) or ""),
        content_type="application/rss+xml", charset="utf-8",
    )


# token -> {"ip": ..., "seen": ts}  (memória; reinício zera)
_active: dict[str, dict] = {}

# ---------------------------------------------------------------- 🌍 feed público com limite de espectadores
# Pilha (LIFO): cabem N ao mesmo tempo. Quem chega com a pilha cheia é o último a entrar,
# então é o primeiro a sair: fica de fora até vagar. Quem já estava assistindo não é derrubado.
VIEW_IDLE = 90             # s sem tocar/sem ping = saiu (vaga liberada)
VIEW_BUDGET_MBPS = float(os.environ.get("VIEW_BUDGET_MBPS", "15"))  # banda que a máquina aguenta servir
_viewers: dict[str, dict[str, float]] = {}  # token -> {aparelho: visto por último} (ordem de chegada)


def is_public(key) -> bool:
    return bool(feed_meta(key).get("public"))


def auto_viewers(key) -> int:
    """Quantos cabem ao mesmo tempo pelo peso dos episódios (bitrate médio) e a banda da máquina."""
    eps = [e for e in _state["episodes"].get(str(key), []) if e.get("duration")]
    if not eps:
        return 3
    mbps = sum(e["size"] * 8 / e["duration"] for e in eps) / len(eps) / 1e6
    return max(1, min(10, int(VIEW_BUDGET_MBPS / max(mbps, 0.1))))


def max_viewers(key) -> int:
    v = feed_meta(key).get("max_viewers")
    return auto_viewers(key) if not v else int(v)


def viewers_now(token: str, now: float | None = None) -> int:
    now = now or time.time()
    stack = _viewers.get(token, {})
    for dev in [d for d, seen in stack.items() if now - seen > VIEW_IDLE]:
        stack.pop(dev)
    return len(stack)


_vinfo: dict[str, dict[str, dict]] = {}   # token -> aparelho -> {"ip", "ua", "since"}
_kicked: dict[str, dict[str, float]] = {}  # token -> aparelho -> até quando tá barrado
KICK_MINUTES = 30


def is_kicked(token: str, device: str, now: float | None = None) -> bool:
    until = _kicked.get(token, {}).get(device)
    return bool(until and (now or time.time()) < until)


def track(token: str, device: str, ip: str = "", ua: str = "", now: float | None = None) -> None:
    """Marca o aparelho como assistindo (pra lista 👀 e pro derrubar), sem limite."""
    now = now or time.time()
    _viewers.setdefault(token, {})[device] = now
    info = _vinfo.setdefault(token, {}).setdefault(device, {"since": now})
    info.update(ip=ip or info.get("ip", ""), ua=ua or info.get("ua", ""))


def admit(key, token: str, device: str, now: float | None = None, ip: str = "", ua: str = "") -> bool:
    """True = pode assistir. Já tá na pilha: renova. Tem vaga: empilha. Cheia: o recém-chegado sai."""
    now = now or time.time()
    if is_kicked(token, device, now):
        return False
    viewers_now(token, now)
    stack = _viewers.setdefault(token, {})
    if device in stack or len(stack) < max_viewers(key):
        track(token, device, ip, ua, now)
        return True
    return False


def watching(key, now: float | None = None) -> list[dict]:
    """Quem tá assistindo agora (mais antigo primeiro)."""
    token = _token(key)
    viewers_now(token, now)
    out = []
    for dev, seen in _viewers.get(token, {}).items():
        info = _vinfo.get(token, {}).get(dev, {})
        out.append({"dev": dev, "seen": seen, "since": info.get("since", seen), "ip": info.get("ip", ""),
                    "ua": _ua_name(info.get("ua", ""))})
    return out


def _ua_name(ua: str) -> str:
    u = ua.lower()
    for k, name in (("appletv", "Apple TV"), ("crkey", "Chromecast"), ("smart-tv", "Smart TV"), ("tizen", "TV Samsung"),
                    ("webos", "TV LG"), ("pocket casts", "Pocket Casts"), ("overcast", "Overcast"),
                    ("applecoremedia", "Apple (AirPlay/Podcasts)"), ("iphone", "iPhone"), ("ipad", "iPad"),
                    ("android", "Android"), ("macintosh", "Mac"), ("windows", "Windows"), ("linux", "Linux")):
        if k in u:
            return name
    return ua[:30] or "?"


def kick(key, device: str | None = None) -> int:
    """Derruba um aparelho (ou todos) e barra por KICK_MINUTES. Libera também a trava de 1 aparelho."""
    token = _token(key)
    stack = _viewers.get(token, {})
    devs = [device] if device else list(stack)
    until = time.time() + KICK_MINUTES * 60
    for d in devs:
        stack.pop(d, None)
        _vinfo.get(token, {}).pop(d, None)
        _kicked.setdefault(token, {})[d] = until
    _active.pop(token, None)
    return len(devs)


def _device_id(request) -> str:
    return request.cookies.get("sv") or f"{_client_ip(request)}|{request.headers.get('User-Agent', '')[:80]}"
_last_share_alert: dict[str, float] = {}
_tg_app = None  # Application do bot, pra mandar alerta pro admin


def _client_ip(request: web.Request) -> str:
    # atrás do proxy do Fly o IP real vem nesse header
    return request.headers.get("Fly-Client-IP") or request.remote or "?"


async def _alert_share(uid: str, ip_old: str, ip_new: str) -> None:
    now = time.time()
    if now - _last_share_alert.get(uid, 0) < 1800 or not _tg_app:
        return
    _last_share_alert[uid] = now
    admin = int(os.environ.get("ADMIN_CHAT_ID", "0"))
    names = _tg_app.bot_data.get("names", lambda: {})()
    try:
        await _tg_app.bot.send_message(
            admin,
            f"🔒 Feed usado em 2 lugares ao mesmo tempo\n👤 {names.get(owner_of(uid), uid)}\n"
            f"IP em uso: {ip_old}\nBarrado: {ip_new}\n\n"
            "Pode ser link compartilhado (ou só o celular trocando de Wi-Fi pra 4G).",
        )
    except Exception:
        log.warning("não consegui mandar alerta de compartilhamento")


async def http_media(request: web.Request) -> web.StreamResponse:
    token, fname = request.match_info["token"], request.match_info["fname"]
    uid = _uid_by_token(token)
    ep = next((e for e in _state["episodes"].get(uid or "", []) if e["file"] == fname), None)
    if not ep:
        raise web.HTTPNotFound()

    # 1 dispositivo por vez: outro IP só entra depois de LOCK_MINUTES sem uso do atual
    ip, now = _client_ip(request), time.time()
    ua = request.headers.get("User-Agent", "")
    log.info("media %s uid=%s ip=%s range=%s ua=%s", fname, uid, ip,
             request.headers.get("Range", "-"), ua[:60])
    dev = _device_id(request)
    if is_kicked(token, dev, now):
        raise web.HTTPForbidden(text="O dono do feed liberou a vaga pra outra pessoa. Tenta mais tarde.")
    if is_public(uid):
        if not admit(uid, token, dev, now, ip, ua):
            raise web.HTTPTooManyRequests(text="Lotado: tem gente demais assistindo agora. Tenta daqui a pouco.")
    else:
        track(token, dev, ip, ua, now)
    if single_device(uid):
        # "aparelho" = app/sistema (User-Agent). Assim o mesmo celular trocando de IPv4 pra IPv6
        # ou de Wi-Fi pra 4G não é barrado; outro aparelho/app no mesmo período é.
        device = ua or ip
        cur = _active.get(token)
        # TV/AirPlay/Chromecast na mesma casa (mesmo IP) não conta como outro lugar
        if cur and cur["device"] != device and cur["ip"] != ip and now - cur["seen"] < LOCK_MINUTES * 60:
            stats.record_blocked(owner_of(uid))
            await _alert_share(uid, cur["ip"], ip)
            raise web.HTTPForbidden(text="Esse feed já está em uso em outro dispositivo.")
        _active[token] = {"device": device, "ip": ip, "seen": now}
    # contabiliza o tráfego de saída (aproximado pelo pedaço pedido)
    if request.method == "GET":
        size = ep["size"]
        try:
            rng = request.http_range
            start = rng.start or 0
            stop = size if rng.stop is None else min(rng.stop, size)
            served = -start if start < 0 else max(0, stop - start)
        except ValueError:
            served = size
        stats.record_served(owner_of(uid), served)
    # FileResponse já trata Range (os apps de podcast pulam pro meio do arquivo)
    return web.FileResponse(MEDIA_DIR / uid / fname, headers={"Content-Type": ep["mime"]})


# ---------------------------------------------------------------- ▶️ assistir no navegador

def _thumb_path(key: str, ep: dict) -> Path:
    return MEDIA_DIR / key / f"{ep['id']}.jpg"


def make_thumb(key: str, ep: dict) -> Path | None:
    """Miniatura do episódio de vídeo (um quadro a ~10% do vídeo)."""
    out = _thumb_path(key, ep)
    if out.exists():
        return out
    src = MEDIA_DIR / key / ep["file"]
    if not src.exists() or not ep.get("mime", "").startswith("video"):
        return None
    at = max(1, int((ep.get("duration") or 10) * 0.1))
    subprocess.run(["ffmpeg", "-v", "error", "-y", "-ss", str(at), "-i", str(src), "-frames:v", "1",
                    "-vf", "scale=480:-2", "-q:v", "4", str(out)], capture_output=True, timeout=60)
    return out if out.exists() else None


async def http_thumb(request: web.Request) -> web.StreamResponse:
    key = _uid_by_token(request.match_info["token"])
    ep = get_episode(key, request.match_info["ep_id"]) if key else None
    if not ep:
        raise web.HTTPNotFound()
    path = await asyncio.to_thread(make_thumb, key, ep)
    if not path:
        raise web.HTTPNotFound()
    return web.FileResponse(path, headers={"Cache-Control": "max-age=86400"})


def _fmt_dur(sec) -> str:
    sec = int(sec or 0)
    return f"{sec // 3600}:{sec % 3600 // 60:02d}:{sec % 60:02d}" if sec >= 3600 else f"{sec // 60}:{sec % 60:02d}"


def watch_html(key: str, token: str) -> str:
    import watchpage
    eps = list(_state["episodes"].get(key, []))
    if cover_path(key):
        cover = f"/cover/{token}.jpg"
    elif eps and eps[0].get("mime", "").startswith("video"):
        cover = f"/thumb/{token}/{eps[0]['id']}.jpg"
    else:
        cover = "/cover.jpg"
    return watchpage.render(feed_name(key), token, is_series(key), eps, cover, time.time())


async def http_watch(request: web.Request, token: str | None = None) -> web.StreamResponse:
    token = token or request.match_info["token"]
    key = _uid_by_token(token)
    if not key:
        raise web.HTTPNotFound()
    dev = request.cookies.get("sv") or uuid.uuid4().hex
    ip, ua = _client_ip(request), request.headers.get("User-Agent", "")
    if is_kicked(token, dev) or (is_public(key) and not admit(key, token, dev, None, ip, ua)):
        resp = web.Response(status=429, content_type="text/html", text=(
            "<!DOCTYPE html><meta charset=utf-8><meta name=viewport content='width=device-width'>"
            "<meta http-equiv=refresh content=30><body style='font:16px system-ui;background:#0f1115;color:#eee;"
            f"padding:24px'><h2>📺 Lotado</h2><p>{max_viewers(key)} pessoa(s) já estão assistindo, que é o máximo "
            "ao mesmo tempo. Essa página tenta de novo sozinha a cada 30 s.</p>"))
    else:
        resp = web.Response(text=watch_html(key, token), content_type="text/html",
                            headers={"Cache-Control": "no-store", "X-Robots-Tag": "noindex"})
    resp.set_cookie("sv", dev, max_age=86400 * 30, httponly=True, samesite="Lax")
    return resp


async def http_ping(request: web.Request) -> web.StreamResponse:
    """A página aberta avisa que a pessoa ainda tá aí (segura a vaga)."""
    token = request.match_info["token"]
    key = _uid_by_token(token)
    if not key:
        raise web.HTTPNotFound()
    dev, ip, ua = _device_id(request), _client_ip(request), request.headers.get("User-Agent", "")
    if is_kicked(token, dev):
        ok = False
    elif is_public(key):
        ok = admit(key, token, dev, None, ip, ua)
    else:
        track(token, dev, ip, ua)
        ok = True
    return web.json_response({"ok": ok, "now": viewers_now(token), "max": max_viewers(key)},
                             status=200 if ok else 429)


# ---------------------------------------------------------------- capa = foto do bot

COVER_FILE = DATA_DIR / "cover.jpg"
USER_COVERS_DIR = DATA_DIR / "covers"
_cover_version = 0


async def refresh_cover() -> None:
    """Baixa a foto de perfil do bot pra usar como capa dos feeds."""
    global _cover_version
    if not _tg_app:
        return
    try:
        bot = _tg_app.bot
        photos = await bot.get_user_profile_photos(bot.id, limit=1)
        if not photos.total_count:
            return
        biggest = photos.photos[0][-1]
        f = await bot.get_file(biggest.file_id)
        COVER_FILE.parent.mkdir(parents=True, exist_ok=True)
        tmp = COVER_FILE.with_suffix(".tmp")
        await f.download_to_drive(tmp)
        tmp.replace(COVER_FILE)
        _cover_version = int(time.time())
        log.info("capa do feed atualizada (%dx%d)", biggest.width, biggest.height)
    except Exception:
        log.warning("não consegui baixar a foto do bot pra capa", exc_info=True)


async def refresh_user_cover(uid) -> bool:
    """Baixa a foto de perfil do Telegram da pessoa pra capa do feed dela.
    Sem foto (ou foto privada pra bots): apaga a capa própria e o feed usa a do bot."""
    if not _tg_app:
        return False
    dest = USER_COVERS_DIR / f"{uid}.jpg"
    try:
        photos = await _tg_app.bot.get_user_profile_photos(int(uid), limit=1)
        if not photos.total_count:
            dest.unlink(missing_ok=True)
            return False
        biggest = photos.photos[0][-1]
        f = await _tg_app.bot.get_file(biggest.file_id)
        dest.parent.mkdir(parents=True, exist_ok=True)
        tmp = dest.with_suffix(".tmp")
        await f.download_to_drive(tmp)
        tmp.replace(dest)
        return True
    except Exception:
        log.warning("não consegui baixar a foto de %s", uid, exc_info=True)
        return False


def cover_path(key) -> Path | None:
    """Capa própria do feed (série com foto) > foto do Telegram do dono > nenhuma (usa a do bot)."""
    for p in (USER_COVERS_DIR / f"{key}.jpg", USER_COVERS_DIR / f"{owner_of(key)}.jpg"):
        if p.exists():
            return p
    return None


async def http_user_cover(request: web.Request) -> web.StreamResponse:
    uid = _uid_by_token(request.match_info["token"])
    path = cover_path(uid) if uid else None
    if not path:
        raise web.HTTPNotFound()
    return web.FileResponse(path, headers={"Content-Type": "image/jpeg", "Cache-Control": "max-age=86400"})


async def http_cover(request: web.Request) -> web.StreamResponse:
    if not COVER_FILE.exists():
        raise web.HTTPNotFound()
    return web.FileResponse(COVER_FILE, headers={"Content-Type": "image/jpeg", "Cache-Control": "max-age=86400"})


async def http_health(request: web.Request) -> web.Response:
    import ytdlp_update
    return web.Response(text=f"ok yt-dlp={ytdlp_update.current()}")


TMP_PREFIXES = ("xvid_", "xaud_", "xfeed_", "pod_", "opt_", "cut_", "conv_", "stt_")


def sweep_tmp(max_age_h: float = 6, api_age_h: float = 2) -> int:
    """Disco do sistema: apaga pastas temporárias esquecidas (de crash/deploy no meio) e os arquivos que
    o servidor local do Telegram baixa (áudios recebidos) e nunca apaga. Devolve bytes liberados."""
    now, freed = time.time(), 0
    tmp = Path(tempfile.gettempdir())
    for d in tmp.iterdir():
        if d.is_dir() and d.name.startswith(TMP_PREFIXES) and now - d.stat().st_mtime > max_age_h * 3600:
            freed += sum(f.stat().st_size for f in d.rglob("*") if f.is_file())
            shutil.rmtree(d, ignore_errors=True)
    for base in (Path("/tmp/tgapi"), Path("/tmp/tgapi-tmp")):
        if not base.exists():
            continue
        for f in base.rglob("*"):
            try:
                if f.is_file() and f.suffix not in (".binlog", ".db") and "binlog" not in f.name \
                        and now - f.stat().st_mtime > api_age_h * 3600:
                    freed += f.stat().st_size
                    f.unlink()
            except OSError:
                pass
    if freed:
        log.info("limpeza de temporários: %.0f MB liberados", freed / 2**20)
    return freed


async def _cleanup_loop() -> None:
    n = 0
    while True:
        if n % 24 == 0:  # capas: no início e depois 1x por dia
            await refresh_cover()
            for uid in list(_state.get("owners", {})):
                await refresh_user_cover(uid)
        n += 1
        try:
            cleanup()
        except Exception:
            log.exception("erro na limpeza")
        try:
            sweep_tmp()
        except Exception:
            log.exception("erro limpando temporários")
        await asyncio.sleep(3600)


def _migrate_optimized_urls() -> None:
    """Uma vez só: episódios otimizados antes da correção ficaram com o mesmo endereço do arquivo
    antigo (o app guardava o tamanho velho e travava). Dá um endereço novo pra eles."""
    st = _state.setdefault("settings", {})
    if st.get("migr_urls_v1"):
        return
    n = 0
    for uid, eps in _state["episodes"].items():
        for ep in eps:
            if ep.get("opt") and ep["file"] == f"{ep['id']}.mp3":
                old = MEDIA_DIR / uid / ep["file"]
                new_name = f"{ep['id']}-{int(time.time())}.mp3"
                if old.exists():
                    old.rename(MEDIA_DIR / uid / new_name)
                    ep["file"] = new_name
                    n += 1
    st["migr_urls_v1"] = True
    _save()
    if n:
        log.info("migração: %d episódio(s) otimizado(s) ganharam endereço novo", n)


EXTRA_SETUP: list = []  # outros módulos penduram rotas aqui (ex.: painel web)


async def start_server(_app=None) -> None:
    """Sobe o servidor HTTP e a limpeza periódica (chamado no post_init do bot)."""
    global _tg_app
    _tg_app = _app
    _load()
    _migrate_optimized_urls()
    if not PUBLIC_URL:
        log.warning("PUBLIC_URL não definido: os links do feed vão sair quebrados")
    web_app = web.Application()
    web_app.add_routes([
        web.get("/feed/{token}.xml", http_feed),
        web.get("/media/{token}/{fname}", http_media),
        web.get("/v/{token}", http_watch),
        web.post("/v/{token}/ping", http_ping),
        web.get("/thumb/{token}/{ep_id}.jpg", http_thumb),
        web.get("/health", http_health),
        web.get("/cover.jpg", http_cover),
        web.get("/cover/{token}.jpg", http_user_cover),
    ])
    for setup in EXTRA_SETUP:
        setup(web_app)
    runner = web.AppRunner(web_app, access_log=None)
    await runner.setup()
    await web.TCPSite(runner, "0.0.0.0", PORT).start()
    asyncio.get_running_loop().create_task(_cleanup_loop())
    log.info("feed RSS no ar na porta %d (%s)", PORT, PUBLIC_URL or "sem PUBLIC_URL")


# ---------------------------------------------------------------- usado pelo painel do admin

def reset_token(uid) -> str:
    _state["tokens"].pop(str(uid), None)
    _save()
    return feed_url(uid)


def clear_feed(uid) -> int:
    eps = _state["episodes"].pop(str(uid), [])
    for ep in eps:
        _delete_episode(str(uid), ep)
    _save()
    return len(eps)


def pending_optimize(uid) -> int:
    return sum(1 for e in _state["episodes"].get(str(uid), []) if not e.get("opt"))


async def optimize_existing(uid, edit=None) -> tuple[int, int]:
    """Recodifica episódios antigos (de antes da otimização). Devolve (quantos, MB economizados).
    edit(texto): coroutine pra atualizar a mensagem de progresso."""
    uid = str(uid)
    done, saved = 0, 0
    todo = [e for e in _state["episodes"].get(uid, [])
            if not e.get("opt") and FEED_BITRATE != "0" and (MEDIA_DIR / uid / e["file"]).exists()]
    for i, ep in enumerate(todo):
        path = MEDIA_DIR / uid / ep["file"]
        workdir = Path(tempfile.mkdtemp(prefix="opt_"))

        def render(f, i=i, ep=ep):
            return (f"⚙️ Otimizando episódio {i + 1} de {len(todo)}\n“{ep['title'][:60]}”\n"
                    f"{bar(f)}\n\nTotal: {bar((i + f) / len(todo))}")
        try:
            if _TRANSCODE_SEM.locked() and edit:
                try:
                    await edit("⏳ Na fila: outra otimização tá rodando, já começo…")
                except Exception:
                    pass
            async with _TRANSCODE_SEM:
                if edit:
                    try:
                        await edit(render(0))
                    except Exception:
                        pass
                out = await run_with_progress(lambda cb: optimize_audio(path, workdir, cb), render, edit)
            # nome NOVO: app que guardou o tamanho antigo do arquivo não fica pedindo pedaço que não existe
            new_name = f"{ep['id']}-{int(time.time())}.mp3"
            dest = MEDIA_DIR / uid / new_name
            before = ep["size"]
            shutil.move(str(out), dest)
            if dest != path:
                path.unlink(missing_ok=True)
            ep.update(file=new_name, mime="audio/mpeg", size=dest.stat().st_size, opt=True)
            saved += before - ep["size"]
            done += 1
            _save()
        except Exception:
            log.exception("falha ao otimizar %s", ep["file"])
        finally:
            shutil.rmtree(workdir, ignore_errors=True)
    return done, saved // (1024 * 1024)


# ---------------------------------------------------------------- episódio a episódio

def prune(uid) -> None:
    """Passou do limite: sai o mais antigo que não estiver fixado."""
    eps = _state["episodes"].get(str(uid), [])
    limit = SERIES_MAX_EPISODES if is_series(uid) else MAX_EPISODES
    while len(eps) > limit:
        victim = next((e for e in eps if not e.get("pinned")), None)
        if not victim:
            break
        eps.remove(victim)
        _delete_episode(str(uid), victim)


def list_episodes(uid) -> list[dict]:
    """Mais novo primeiro."""
    return list(reversed(_state["episodes"].get(str(uid), [])))


def get_episode(uid, ep_id: str) -> dict | None:
    return next((e for e in _state["episodes"].get(str(uid), []) if e["id"] == ep_id), None)


def delete_episode(uid, ep_id: str) -> bool:
    eps = _state["episodes"].get(str(uid), [])
    ep = get_episode(uid, ep_id)
    if not ep:
        return False
    eps.remove(ep)
    _delete_episode(str(uid), ep)
    _save()
    return True


def rename_episode(uid, ep_id: str, title: str) -> bool:
    ep = get_episode(uid, ep_id)
    if not ep:
        return False
    ep["title"] = title.strip()[:200]
    _save()
    return True


def toggle_pin(uid, ep_id: str) -> bool:
    """Fixado = não expira e não sai pelo limite de episódios."""
    ep = get_episode(uid, ep_id)
    if not ep:
        return False
    ep["pinned"] = not ep.get("pinned", False)
    _save()
    return ep["pinned"]


def expires_in_days(uid, ep: dict) -> float | None:
    ttl = ttl_days(uid)
    if ttl <= 0 or ep.get("pinned"):
        return None
    return max(0.0, (ep["ts"] + ttl * 86400 - time.time()) / 86400)


async def _job_optimize(bot, p: dict, resumed: bool) -> None:
    """Otimiza os episódios antigos de p["uid"] e mostra o progresso pra p["chat_id"]."""
    who = p.get("label") or ""
    prog = await bot.send_message(
        p["chat_id"], ("♻️ O bot reiniciou no meio; retomando a otimização…" if resumed
                       else f"⚙️ Começando a otimização{who}…"))
    n, mb = await optimize_existing(p["uid"], edit=prog.edit_text)
    try:
        await prog.edit_text(f"✅ Otimizei {n} episódio(s){who} (economizou {mb} MB).\n"
                             "Atualiza o feed no app e, se tinha baixado algum, apaga o download e baixa de novo.")
    except Exception:
        pass
    await bot.send_message(p["chat_id"], "✅ Otimização terminou.")


# ---------------------------------------------------------------- 📺 séries (feed de vídeo com temporadas)

_EP_PREFIX = re.compile(r"^\s*🎞️\s*Epis[oó]dio\s*\d+/\d+\s*")


def series_title(caption: str | None, name: str | None) -> str:
    """Título do episódio: 1ª linha da legenda (sem o "🎞️ Episódio 2/6") ou o nome do arquivo."""
    cap = _EP_PREFIX.sub("", caption or "").strip()
    if cap:
        return cap.split("\n")[0].strip()[:150]
    return _clean_filename(name) if name else ""


# ---------------------------------------------------------------- 🧹 duplicatas (impressão digital do vídeo)
# Mesmo vídeo em arquivos diferentes (outra qualidade, recomprimido, baixado de novo) não bate pelo hash.
# Então cada episódio ganha uma "impressão digital": 8 quadros em pontos fixos (5%…95%), cada um reduzido
# a 9×8 cinza e virado num dHash de 64 bits. Dois vídeos são o mesmo se a duração bate (diferença < 1 s ou 2%) e os quadros
# batem (distância média ≤ 10 bits de 64). Barato: 8 seeks rápidos, sem decodificar o vídeo todo.
FP_POINTS = (0.05, 0.17, 0.3, 0.42, 0.55, 0.68, 0.8, 0.95)


def video_fingerprint(path: Path, dur: float, cb=None) -> list[int] | None:
    if not dur:
        return None
    out = []
    for i, f in enumerate(FP_POINTS):
        if cb:
            cb(i / len(FP_POINTS))
        r = subprocess.run(["ffmpeg", "-v", "error", "-ss", f"{dur * f:.2f}", "-i", str(path), "-frames:v", "1",
                            "-vf", "scale=9:8,format=gray", "-f", "rawvideo", "-"], capture_output=True, timeout=60)
        px = r.stdout
        if len(px) < 72:
            return None
        bits = 0
        for y in range(8):
            for x in range(8):
                bits = (bits << 1) | (px[y * 9 + x] > px[y * 9 + x + 1])
        out.append(bits)
    return out


def same_video(a: dict, b: dict) -> bool:
    fa, fb = a.get("vfp"), b.get("vfp")
    if not fa or not fb or len(fa) != len(fb):
        return False
    da, db = a.get("duration") or 0, b.get("duration") or 0
    if abs(da - db) >= max(1.0, 0.02 * max(da, db)):
        return False
    return sum(bin(x ^ y).count("1") for x, y in zip(fa, fb)) / len(fa) <= 10


def find_same(key, ep: dict) -> dict | None:
    return next((e for e in _state["episodes"].get(str(key), []) if e is not ep and same_video(e, ep)), None)


async def dedupe(key, edit=None) -> list[dict]:
    """Calcula as impressões que faltam e apaga as cópias (fica o episódio mais antigo).
    Depois renumera cada temporada (sem buracos). Devolve os apagados."""
    key = str(key)
    eps = _state["episodes"].get(key, [])
    todo = [e for e in eps if "vfp" not in e and e.get("mime", "").startswith("video")]
    for i, e in enumerate(todo):
        if edit:
            try:
                await edit(f"🧹 Procurando duplicados\n{bar(i / len(todo))}\n\nAnalisando {i + 1}/{len(todo)}: "
                           f"{e['title'][:50]}")
            except Exception:
                pass
        e["vfp"] = await asyncio.to_thread(video_fingerprint, MEDIA_DIR / key / e["file"], e.get("duration") or 0)
    removed, keep = [], []
    for e in sorted(eps, key=lambda x: x["ts"]):
        if any(same_video(k, e) or (e.get("sha") and e.get("sha") == k.get("sha")) for k in keep):
            removed.append(e)
        else:
            keep.append(e)
    for e in removed:
        eps.remove(e)
        _delete_episode(key, e)
    if removed and is_series(key):
        renumber(key)
    _save()
    return removed


_SE_TAG = re.compile(r"^T\d+E\d+\s*·\s*")


def move_episode(src_key, eid: str, dst_key) -> dict | None:
    """Move o episódio (arquivo, miniatura, transcrição) pra outro feed da mesma pessoa.
    Pra série: entra na temporada atual como o próximo episódio. Saindo de série: perde o T1E1."""
    src_key, dst_key = str(src_key), str(dst_key)
    eps = _state["episodes"].get(src_key, [])
    ep = next((e for e in eps if e["id"] == eid), None)
    if not ep or src_key == dst_key:
        return None
    (MEDIA_DIR / dst_key).mkdir(parents=True, exist_ok=True)
    for name in (ep["file"], f"{eid}.jpg", f"{eid}.txt"):
        src = MEDIA_DIR / src_key / name
        if src.exists():
            shutil.move(str(src), MEDIA_DIR / dst_key / name)
    eps.remove(ep)
    title = _SE_TAG.sub("", ep["title"])
    if is_series(dst_key):
        s = season(dst_key)
        n = next_episode_number(dst_key, s)
        ep.update(season=s, episode=n, title=f"T{s}E{n} · {title}"[:200], pinned=False)
    else:
        ep.pop("season", None)
        ep.pop("episode", None)
        ep["title"] = title
        ep["pinned"] = True  # veio de outro lugar: não some pelo prazo sem você querer
    _state["episodes"].setdefault(dst_key, []).append(ep)
    if is_series(src_key):
        renumber(src_key)
    _save()
    return ep


def _refresh_file(key: str, ep: dict, path: Path) -> None:
    ep["size"] = path.stat().st_size
    ep["duration"] = int(probe_duration(path))
    ep["sha"] = _sha256(path)
    ep.pop("vfp", None)
    (MEDIA_DIR / key / f"{ep['id']}.jpg").unlink(missing_ok=True)  # miniatura nova na próxima vez


def trim_episode(key, eid: str, start: float, end: float, cb=None) -> dict:
    """Deixa só o trecho start–end (sem recomprimir: corta no keyframe mais próximo, é instantâneo)."""
    from progress import ffmpeg_run
    key = str(key)
    ep = get_episode(key, eid)
    src = MEDIA_DIR / key / ep["file"]
    tmp = src.with_name(f"{eid}.cut{src.suffix}")
    ffmpeg_run(["ffmpeg", "-v", "error", "-y", "-ss", f"{start:.3f}", "-i", str(src), "-t", f"{end - start:.3f}",
                "-map", "0", "-c", "copy", "-avoid_negative_ts", "make_zero", "-movflags", "+faststart", str(tmp)],
               end - start, cb)
    os.replace(tmp, src)
    _refresh_file(key, ep, src)
    _save()
    return ep


def split_episode(key, eid: str, minutes: float, cb=None) -> list[dict]:
    """Divide em partes de N minutos (sem recomprimir). Na série, as partes viram episódios seguidos."""
    from progress import ffmpeg_run
    key = str(key)
    ep = get_episode(key, eid)
    src = MEDIA_DIR / key / ep["file"]
    dur = probe_duration(src)
    outdir = MEDIA_DIR / key / f"{eid}_split"
    shutil.rmtree(outdir, ignore_errors=True)
    outdir.mkdir()
    ffmpeg_run(["ffmpeg", "-v", "error", "-y", "-i", str(src), "-map", "0", "-c", "copy", "-f", "segment",
                "-segment_time", f"{minutes * 60:.2f}", "-reset_timestamps", "1",
                "-segment_format_options", "movflags=+faststart", str(outdir / f"p%03d{src.suffix}")], dur, cb)
    parts = sorted(outdir.glob("p*"))
    if len(parts) < 2:
        shutil.rmtree(outdir, ignore_errors=True)
        return [ep]
    eps = _state["episodes"][key]
    pos = eps.index(ep)
    base = _SE_TAG.sub("", ep["title"])
    new = []
    for i, p in enumerate(parts, 1):
        nid = uuid.uuid4().hex[:12]
        dest = MEDIA_DIR / key / f"{nid}{src.suffix}"
        os.replace(p, dest)
        e = {k: v for k, v in ep.items() if k not in ("vfp", "summary", "src")}
        e.update(id=nid, file=dest.name, title=f"{base} ({i}/{len(parts)})", ts=ep["ts"] + i / 1000)
        if is_series(key):
            e["episode"] = ep.get("episode", 0) + i / 100  # fica entre o original e o próximo; renumera abaixo
            e["title"] = f"T{ep.get('season', 1)}E0 · {e['title']}"
        _refresh_file(key, e, dest)
        new.append(e)
    shutil.rmtree(outdir, ignore_errors=True)
    eps[pos:pos + 1] = new
    _delete_episode(key, ep)
    if is_series(key):
        renumber(key)
    _save()
    return new


def renumber(key) -> None:
    """E1, E2, E3… de novo em cada temporada, na ordem atual (e o título acompanha)."""
    by_season: dict[int, list] = {}
    for e in sorted(_state["episodes"].get(str(key), []), key=lambda x: (x.get("season", 1), x.get("episode", 0))):
        by_season.setdefault(e.get("season", 1), []).append(e)
    for s, lst in by_season.items():
        for n, e in enumerate(lst, 1):
            e["title"] = re.sub(r"^T\d+E\d+", f"T{s}E{n}", e["title"])
            e["episode"] = n


async def ingest_video(key: str, src: Path, workdir: Path, title: str, edit, unique: str | None = None,
                       prog=None) -> str:
    """Põe um vídeo na série (temporada atual, próximo número). Sem recomprimir: só ajusta pra tocar rápido.
    prog(etapa, fração): barrinha de progresso (senão, edit(texto) a cada etapa)."""
    from progress import copy_with_progress, ffmpeg_run
    key = str(key)

    async def step(stage, frac=None):
        if prog:
            prog(stage, frac)
        else:
            await edit(stage)
    await step("🔎 Conferindo se é repetido…")
    sha = await asyncio.to_thread(_sha256, src)
    dup = _find_dup(key, "sha", sha)
    if dup:
        return _dup_msg(dup)
    st = "📺 Ajustando o vídeo pra tocar rápido no navegador…"
    await step(st, 0.0)
    out = workdir / "fast.mp4"
    dur = await asyncio.to_thread(probe_duration, src)
    try:
        await asyncio.to_thread(ffmpeg_run, ["ffmpeg", "-v", "error", "-y", "-i", str(src), "-map", "0", "-c", "copy",
                                             "-movflags", "+faststart", str(out)], dur,
                                (lambda f: prog(st, f)) if prog else None)
    except subprocess.CalledProcessError:
        out = src  # formato estranho: vai como veio
    if not out.exists():
        out = src
    dur = await asyncio.to_thread(probe_duration, out)
    st = "🧹 Conferindo se esse vídeo já não tá na série…"
    await step(st, 0.0)
    vfp = await asyncio.to_thread(video_fingerprint, out, dur, (lambda f: prog(st, f)) if prog else None)
    twin = find_same(key, {"vfp": vfp, "duration": dur})
    if twin:  # mesmo vídeo com outro arquivo (outra qualidade/baixado de novo)
        return f"♻️ Esse vídeo já tá na série: “{twin['title'][:80]}”. Não adicionei de novo."
    s = season(key)
    n = next_episode_number(key, s)
    ep_id = uuid.uuid4().hex[:12]
    dest = MEDIA_DIR / key / f"{ep_id}.mp4"
    dest.parent.mkdir(parents=True, exist_ok=True)
    st = "💾 Guardando no volume…"
    await step(st, 0.0)
    try:
        os.rename(out, dest)  # mesmo disco: instantâneo
    except OSError:
        await asyncio.to_thread(copy_with_progress, str(out), str(dest), (lambda f: prog(st, f)) if prog else None)
    title = title or f"Episódio {n}"
    eps = _state["episodes"].setdefault(key, [])
    eps.append({"id": ep_id, "title": f"T{s}E{n} · {title}"[:200], "file": dest.name, "mime": "video/mp4",
                "size": dest.stat().st_size, "duration": int(dur),
                "ts": time.time(), "src": unique, "sha": sha, "opt": True, "season": s, "episode": n, "vfp": vfp})
    stats.record(owner_of(key), "audio", dest.stat().st_size)
    prune(key)
    _save()
    await asyncio.to_thread(make_thumb, key, eps[-1])
    return (f"📺 “{feed_name(key)}” · T{s}E{n}: {title[:80]}\n\n▶️ Assistir: {nice_url(key)}\n\n"
            "Próximo vídeo que você mandar vira o episódio seguinte. Nova temporada: /temporada")


async def _job_series_tg(bot, p: dict, resumed: bool) -> None:
    """Baixa o vídeo do Telegram (mandado pra cá ou o próprio vídeo do bot) e põe na série."""
    async def edit(text, **kw):
        try:
            await bot.edit_message_text(text, chat_id=p["chat_id"], message_id=p["status_id"], **kw)
        except Exception:
            pass
    if resumed:
        await edit("♻️ O bot reiniciou no meio; retomando esse episódio…")
    try:
        text = await _series_add(bot, p["key"], p, edit)
        await edit(text or "⏭️ Curto demais pra série.", disable_web_page_preview=True)
    except Exception:
        log.exception("falha ao pôr vídeo na série %s", p.get("key"))
        await edit("❌ Não consegui pôr esse vídeo na série.")


async def _series_add(bot, key: str, item: dict, edit, header: str = "") -> str:
    """item: file_id, unique, size, title. Pega o arquivo do Telegram e vira episódio."""
    from progress import Progress
    workdir = Path(tempfile.mkdtemp(prefix="pod_"))
    src = workdir / "original.mp4"
    title = (item.get("title") or "")[:70]
    pr = Progress(edit, title=(header + (f"🎬 {title}" if title else "")).strip())
    await pr.__aenter__()
    try:
        free = shutil.disk_usage(MEDIA_DIR if MEDIA_DIR.exists() else DATA_DIR).free
        if item.get("size") and free < item["size"] * 1.2:
            return (f"💾 Sem espaço no volume pra esse episódio ({item['size'] / 2**30:.1f} GB). "
                    "Apaga episódios antigos ou aumenta o volume.")
        mb = f" ({item['size'] / 2**20:.0f} MB)" if item.get("size") else ""
        pr.set(f"⏬ Pegando o vídeo do Telegram{mb}…", None)
        await pr.flush()
        tg_file = await bot.get_file(item["file_id"], read_timeout=1800)
        if LOCAL_API and tg_file.file_path and Path(tg_file.file_path).is_absolute():
            shutil.move(tg_file.file_path, src)  # o servidor local já tem o arquivo: só move
        else:
            await tg_file.download_to_drive(src, read_timeout=1800)
        mins = series_min_minutes(key)
        if item.get("dur") is None and mins and probe_duration(src) < mins * 60:
            return None  # veio do histórico (sem duração conhecida) e é curto demais
        return await ingest_video(key, src, workdir, item.get("title") or "", edit, unique=item.get("unique"),
                                  prog=pr.set)
    finally:
        await pr.__aexit__(None, None, None)
        shutil.rmtree(workdir, ignore_errors=True)


async def _job_series_batch(bot, p: dict, resumed: bool) -> None:
    """Vários vídeos recentes de uma vez, numa mensagem de progresso só."""
    items = p["items"]
    done, skipped = p.setdefault("done", 0), 0

    async def edit(text, **kw):
        try:
            await bot.edit_message_text(text, chat_id=p["chat_id"], message_id=p["status_id"])
        except Exception:
            pass
    for item in items[done:]:
        if _find_dup(p["key"], "src", item.get("unique")):
            skipped += 1
        else:
            header = (f"📺 “{feed_name(p['key'])}”: vídeo {p['done'] + 1} de {len(items)}\n"
                      f"Total: {bar(p['done'] / len(items))}\n\n")
            try:
                if await _series_add(bot, p["key"], item, edit, header) is None:
                    skipped += 1
            except Exception:
                log.exception("falha num vídeo do lote da série")
                skipped += 1
        p["done"] += 1
    added = len(items) - skipped
    try:
        await bot.edit_message_text(
            f"✅ {added} episódio(s) em “{feed_name(p['key'])}”" + (f" ({skipped} pulado(s))" if skipped else "")
            + f".\n\n🎧 {feed_url(p['key'])}", chat_id=p["chat_id"], message_id=p["status_id"],
            disable_web_page_preview=True)
    except Exception:
        pass


# ---------------------------------------------------------------- vídeos recentes (pra pôr na série depois)
RECENT_MAX = 40


def remember_video(uid, video, title: str, author: str = "") -> None:
    """Guarda os vídeos que o bot mandou pra pessoa (file_id do Telegram: não ocupa disco)."""
    if not video:
        return
    lst = _state.setdefault("recent", {}).setdefault(str(uid), [])
    lst[:] = [r for r in lst if r["unique"] != video.file_unique_id]
    lst.append({"file_id": video.file_id, "unique": video.file_unique_id, "dur": video.duration or 0,
                "size": video.file_size or 0, "title": series_title(title, None) or "Vídeo", "ts": time.time(),
                "author": author})
    del lst[:-RECENT_MAX]
    _save()


def recent_for(uid, key, limit: int = 10) -> list[dict]:
    """Mais novos primeiro, só os que passam do mínimo da série e ainda não estão nela."""
    min_s = series_min_minutes(key) * 60
    out = [r for r in reversed(_state.get("recent", {}).get(str(uid), []))
           if r["dur"] >= min_s and not _find_dup(key, "src", r["unique"])]
    return out[:limit]


def history_for(uid, key, limit: int = 15) -> list[dict]:
    """Vídeos de ANTES da lista de recentes: o que tá no cache do bot (admin vê tudo que o bot baixou;
    os outros, só o que salvaram no 🔖). Sem duração conhecida: o mínimo é checado na hora de adicionar."""
    import hashlib

    import downloader
    import tools
    from config import ADMIN_ID
    if not downloader._cache:
        downloader._cache_load()
    if owner_of(key) == ADMIN_ID and int(uid) == ADMIN_ID:
        allowed = None
    else:
        allowed = {(downloader.link_get(i["lid"]) or {}).get("url") for i in tools.saved_list(int(uid))}
    known = {r["file_id"] for r in _state.get("recent", {}).get(str(uid), [])}
    mins = series_min_minutes(key) * 60
    seen, out = set(), []
    entries = list(downloader._cache.items())
    for pos, (ck, entry) in enumerate(reversed(entries)):
        url = ck.rsplit("|", 1)[0]
        if url in seen or (allowed is not None and url not in allowed):
            continue
        seen.add(url)
        ids = entry.get("ids") or []
        post = entry.get("post") or {}
        title = series_title(post.get("title"), None) or "Vídeo"
        meta = entry.get("meta") or {}
        for i, fid in enumerate(ids):
            unique = "h" + hashlib.sha1(fid.encode()).hexdigest()[:12]
            if fid in known or _find_dup(key, "src", unique):
                continue
            dur = _part_duration(meta, i, len(ids))
            if dur is not None and dur < mins:
                continue  # sabemos que é curto: nem mostra
            out.append({"file_id": fid, "unique": unique, "dur": dur, "size": 0, "url": url,
                        "title": f"{title} ({i + 1}/{len(ids)})" if len(ids) > 1 else title,
                        "author": meta.get("author") or post.get("author", ""), "posted": meta.get("ts") or 0,
                        "ts": len(entries) - pos + i / 100, "old": True})
        if len(out) >= limit:
            break
    return out[:limit]


def _part_duration(meta: dict, i: int, n: int) -> float | None:
    durs = meta.get("durs")
    if not durs:
        return None
    if meta.get("parts") or len(durs) == n:  # uma duração por arquivo enviado
        return durs[i] if i < len(durs) else None
    if len(durs) == 1 and n > 1:  # vídeo enorme fatiado em episódios de ~30 min
        import downloader
        seg = downloader.PART_SECONDS
        return max(0.0, min(seg, durs[0] - i * seg))
    return durs[0] if durs else None


async def fill_history_meta(uid, key, limit: int = 40) -> int:
    """Busca duração/autor/data dos vídeos antigos do X que ainda não têm (fxtwitter, em paralelo)."""
    import downloader
    if not downloader._cache:
        downloader._cache_load()
    todo = []
    for ck, entry in reversed(list(downloader._cache.items())):
        if "meta" not in entry and ("x.com/" in ck or "twitter.com/" in ck):
            todo.append((ck, entry))
        if len(todo) >= limit:
            break
    if not todo:
        return 0
    sem = asyncio.Semaphore(8)

    async def one(ck):
        async with sem:
            return await asyncio.to_thread(downloader.x_meta, ck.rsplit("|", 1)[0])
    metas = await asyncio.gather(*(one(ck) for ck, _ in todo), return_exceptions=True)
    n = 0
    for (ck, entry), meta in zip(todo, metas):
        entry["meta"] = meta if isinstance(meta, dict) else {}
        n += 1
    downloader.cache_save()
    return n


def candidates(uid, key) -> list[dict]:
    return recent_for(uid, key) + history_for(uid, key)


def series_min_minutes(key) -> int:
    return int(feed_meta(key).get("min_minutes", 5))


def series_auto(key) -> bool:
    return bool(feed_meta(key).get("auto"))


def set_series_opt(key, **kw) -> None:
    _state.setdefault("feeds", {}).setdefault(str(key), {}).update(kw)
    _save()


async def add_recent(bot, key: str, chat_id: int, items: list[dict]) -> None:
    """Põe os vídeos escolhidos na série, do mais antigo pro mais novo (numeração na ordem)."""
    items = sorted(items, key=lambda r: r["ts"])
    status = await bot.send_message(chat_id, f"📺 Adicionando {len(items)} vídeo(s) em “{feed_name(key)}”…")
    await jobq.run("series_batch", bot, {"key": key, "chat_id": chat_id, "status_id": status.message_id,
                                         "items": items})


async def queue_series_video(bot, uid: int, key: str, chat_id: int, media, caption: str | None,
                             reply_to: int | None = None) -> None:
    unique = getattr(media, "file_unique_id", None)
    dup = unique and _find_dup(key, "src", unique)
    if dup:
        await bot.send_message(chat_id, _dup_msg(dup), reply_to_message_id=reply_to)
        return
    status = await bot.send_message(chat_id, f"📺 Indo pra “{feed_name(key)}”…", reply_to_message_id=reply_to)
    await jobq.run("series_tg", bot, {
        "key": key, "chat_id": chat_id, "status_id": status.message_id, "file_id": media.file_id,
        "unique": unique, "size": getattr(media, "file_size", 0) or 0,
        "title": series_title(caption, getattr(media, "file_name", None))})


async def on_video(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    """Vídeo mandado no privado: se o feed ativo é uma série, vira episódio. Senão segue o fluxo normal."""
    import users
    msg, uid = update.message, update.effective_user.id
    key = active_feed(uid)
    if not is_series(key):
        if msg.caption:  # pode ter link na legenda
            import handlers
            await handlers.handle(update, context)
        else:
            await msg.reply_text("📺 Pra guardar vídeos num feed, cria uma série em /meusfeeds e deixa ela ativa.")
        return
    if not users.can(uid, "audio"):
        await msg.reply_text("🔒 Você não tem permissão de feed.")
        return
    blocked = users.quota_block(uid)
    if blocked:
        await msg.reply_text(blocked)
        return
    media = msg.video or msg.document
    if media.file_size and media.file_size > MAX_DOWNLOAD:
        await msg.reply_text(f"😕 Esse vídeo passa do limite de {MAX_DOWNLOAD // 2**20} MB.")
        return
    await queue_series_video(context.bot, uid, key, msg.chat_id, media, msg.caption, msg.message_id)


async def on_photo(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    """Foto no privado = capa do feed ativo."""
    import users
    uid = update.effective_user.id
    if update.message.caption:  # foto com legenda: pode ser link, segue o fluxo normal
        import handlers
        await handlers.handle(update, context)
        return
    if not users.can(uid, "audio"):
        return
    key = active_feed(uid)
    f = await context.bot.get_file(update.message.photo[-1].file_id)
    dest = USER_COVERS_DIR / f"{key}.jpg"
    dest.parent.mkdir(parents=True, exist_ok=True)
    await f.download_to_drive(dest)
    await update.message.reply_text(f"🖼️ Capa de “{feed_name(key)}” atualizada. Atualiza o feed no app.")


jobq.register("podcast_tg", _job_podcast_tg)
jobq.register("optimize", _job_optimize)
jobq.register("series_tg", _job_series_tg)
jobq.register("series_batch", _job_series_batch)


# ---------------------------------------------------------------- 📝 transcrição + resumo

def schedule_summaries(uid, ep_ids: list[str], chat_id: int | None = None) -> None:
    """Se a IA tá configurada (e a pessoa não desligou), transcreve e resume em segundo plano."""
    import ai
    import users
    if is_series(uid) or not ai.enabled() or not users.get_pref(owner_of(uid), "auto_summary", True) \
            or not _tg_app:
        return
    for eid in ep_ids:
        try:
            asyncio.get_running_loop().create_task(jobq.run(
                "transcribe", _tg_app.bot, {"uid": str(uid), "ep_id": eid, "chat_id": chat_id or owner_of(uid)}))
        except RuntimeError:
            pass


async def _job_transcribe(bot, p: dict, resumed: bool) -> None:
    import ai
    from telegram import InlineKeyboardButton, InlineKeyboardMarkup
    uid, eid = str(p["uid"]), p["ep_id"]
    ep = get_episode(uid, eid)
    if not ep:
        return
    try:
        text = get_transcript(uid, eid)
        if not text:
            text = await ai.transcribe(MEDIA_DIR / uid / ep["file"])
            transcript_path(uid, eid).write_text(text)
        if not ep.get("summary") and ai.llm_enabled():
            ep["summary"] = await ai.summarize(ep["title"], text, int(ep.get("duration") or 0))
            _save()
        if p.get("chat_id") and ep.get("summary"):
            await bot.send_message(
                p["chat_id"], ai.format_summary(ep["title"], ep["summary"]), disable_notification=True,
                reply_markup=InlineKeyboardMarkup([[InlineKeyboardButton("❓ Perguntar sobre o episódio",
                                                                         callback_data=f"ep:a:{eid}:0")]]))
    except Exception:
        log.exception("falha ao transcrever/resumir %s", eid)
        if p.get("chat_id"):
            await bot.send_message(p["chat_id"], f"❌ Não consegui resumir “{ep['title'][:60]}”.")


jobq.register("transcribe", _job_transcribe)
