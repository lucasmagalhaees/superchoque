"""Download de vídeo (X/Twitter e YouTube Shorts) com yt-dlp + compressão com ffmpeg."""
import asyncio
import json
import logging
import os
import re
import shutil
import subprocess
import tempfile
import time
from pathlib import Path

import yt_dlp

from config import MAX_BYTES

log = logging.getLogger("x-video-bot.downloader")

SHRINK_SEM = asyncio.Semaphore(1)  # só 1 compressão por vez (CPU/RAM da VM são pequenas)


X_RE = re.compile(
    r"https?://(?:www\.|mobile\.)?(?:twitter\.com|x\.com|fxtwitter\.com|vxtwitter\.com|fixupx\.com)"
    r"/\w+/status/\d+[^\s]*",
    re.IGNORECASE,
)


# Só Shorts: youtube.com/shorts/<id> (vídeo normal do YouTube é ignorado de propósito)
SHORTS_RE = re.compile(
    r"https?://(?:www\.|m\.)?youtube\.com/shorts/([\w-]{11})[^\s]*",
    re.IGNORECASE,
)




# TikTok: link completo (tiktok.com/@user/video/<id>) ou curto (vm./vt.tiktok.com/<código>)
TIKTOK_RE = re.compile(
    r"https?://(?:(?:www\.|m\.)?tiktok\.com/@[\w.-]+/(?:video|photo)/\d+|(?:vm|vt)\.tiktok\.com/\w+|"
    r"(?:www\.)?tiktok\.com/t/\w+)[^\s]*",
    re.IGNORECASE,
)
# Instagram: Reels e posts com vídeo
INSTA_RE = re.compile(
    r"https?://(?:www\.)?instagram\.com/(?:[\w.]+/)?(reels?|p|tv)/([\w-]+)[^\s]*",
    re.IGNORECASE,
)


def _cookies_file(env: str, name: str) -> Path | None:
    """Conteúdo de um cookies.txt (formato Netscape) vindo de uma env var, opcional."""
    data = os.environ.get(env)
    if not data:
        return None
    path = Path(tempfile.gettempdir()) / name
    path.write_text(data.replace("\\n", "\n"))
    return path


COOKIES = {"x": _cookies_file("X_COOKIES", "x_cookies.txt"), "yt": _cookies_file("YT_COOKIES", "yt_cookies.txt"),
           "tt": _cookies_file("TT_COOKIES", "tt_cookies.txt"), "ig": _cookies_file("IG_COOKIES", "ig_cookies.txt")}
COOKIE_ENV = {"x": "X_COOKIES", "yt": "YT_COOKIES", "tt": "TT_COOKIES", "ig": "IG_COOKIES"}


def find_links(text: str) -> list[tuple[str, str]]:
    """Devolve [(fonte, url_normalizada)] na ordem em que aparecem."""
    found = []
    for m in X_RE.finditer(text):
        url = re.sub(r"(fxtwitter|vxtwitter|fixupx)\.com", "x.com", m.group(0), flags=re.I)
        found.append((m.start(), "x", url.split("?")[0]))
    for m in SHORTS_RE.finditer(text):
        found.append((m.start(), "yt", f"https://www.youtube.com/shorts/{m.group(1)}"))
    for m in TIKTOK_RE.finditer(text):
        found.append((m.start(), "tt", m.group(0).split("?")[0].rstrip("/")))
    for m in INSTA_RE.finditer(text):
        kind = "reel" if m.group(1).lower().startswith("reel") else m.group(1).lower()
        found.append((m.start(), "ig", f"https://www.instagram.com/{kind}/{m.group(2)}/"))
    return [(src, url) for _, src, url in sorted(found)]


# X: tenta primeiro a API do fxtwitter/vxtwitter (rápida), yt-dlp depois. "0" inverte a ordem.
X_API_FIRST = os.environ.get("X_API_FIRST", "1") != "0"

QUALITIES = {"480": "📱 480p", "720": "💻 720p", "1080": "🔥 Melhor (até 1080p)"}
DEFAULT_QUALITY = "1080"


def _video_format(source: str, quality: str) -> str:
    h = int(quality) if quality in QUALITIES else 1080
    if source == "tt":  # TikTok: evita a versão "download", que vem com marca d'água
        return f"b[height<={h}][format_id!*=download]/b[height<={h}]/b"
    if source == "ig":
        return f"bv*[height<={h}]+ba/b[height<={h}]/b"
    if source == "yt":  # prefere H.264 (toca em qualquer celular)
        return (f"bv*[height<={h}][vcodec^=avc1]+ba[ext=m4a]/bv*[height<={h}]+ba/b[height<={h}]/b")
    return (f"bv*[height<={h}][ext=mp4]+ba[ext=m4a]/b[height<={h}][ext=mp4]/"
            f"bv*[height<={h}]+ba/b[height<={h}]/b")


def download(url: str, workdir: Path, source: str, quality: str = DEFAULT_QUALITY,
             audio_only: bool = False, progress=None) -> tuple[list[Path], dict]:
    """Baixa o vídeo (ou só o áudio, em MP3). Devolve (arquivos, info do post).
    progress(etapa, fração) é chamado no caminho (de outra thread)."""
    prog = progress or (lambda *a: None)
    opts = {
        "outtmpl": str(workdir / "%(id)s_%(autonumber)s.%(ext)s"),
        "format": _video_format(source, quality),
        "merge_output_format": "mp4",
        # índice no começo do arquivo: o Telegram lê as dimensões e começa a tocar antes
        "postprocessor_args": {"merger": ["-movflags", "+faststart"]},
        "quiet": True,
        "no_warnings": True,
        # sem insistir: se o X bloquear, cai rápido pro plano B em vez de ficar tentando de novo
        "retries": 1, "extractor_retries": 1, "fragment_retries": 1, "socket_timeout": 15,
        "noplaylist": source in ("yt", "tt"),  # tweet/carrossel com vários vídeos vira "playlist"
    }
    if source == "yt":
        opts["js_runtimes"] = {"node": {}}  # imagem é Alpine: usa o Node como runtime JS
    if audio_only:
        opts["format"] = "bestaudio/best"
        opts["postprocessors"] = [{"key": "FFmpegExtractAudio", "preferredcodec": "mp3",
                                   "preferredquality": "192"}]
        opts.pop("merge_output_format")
        opts.pop("postprocessor_args")
    if COOKIES[source]:
        opts["cookiefile"] = str(COOKIES[source])

    def hook(d):
        if d.get("status") == "downloading":
            total = d.get("total_bytes") or d.get("total_bytes_estimate")
            if total:
                prog("⏬ Baixando…", d.get("downloaded_bytes", 0) / total)
        elif d.get("status") == "finished":
            prog("🔧 Juntando vídeo e áudio…" if not audio_only else "🎵 Convertendo pra MP3…", None)
    opts["progress_hooks"] = [hook]
    exts = {".mp3"} if audio_only else {".mp4", ".mov", ".webm", ".mkv"}
    t0 = time.monotonic()
    if source == "x" and X_API_FIRST:
        # X: a API do fxtwitter responde em ~1 s e já dá o MP4 direto; o yt-dlp vira o plano B
        try:
            files, post = _x_fallback(url, workdir, quality, audio_only, prog)
            log.info("X via API em %.1fs: %s", time.monotonic() - t0, url)
            return files, post
        except Exception as e:
            log.warning("API do X falhou (%s); tentando o yt-dlp", e)
    try:
        with yt_dlp.YoutubeDL(opts) as ydl:
            info = ydl.extract_info(url, download=True) or {}
    except yt_dlp.utils.DownloadError as e:
        if source != "x":
            raise
        # o X vive bloqueando o acesso sem login (principalmente de IP de datacenter).
        # Plano B: APIs públicas do fxtwitter/vxtwitter, que devolvem o link direto do MP4.
        if X_API_FIRST:
            raise  # a API já foi tentada antes
        log.warning("yt-dlp falhou no X (%s); tentando o plano B", str(e)[:200])
        try:
            return _x_fallback(url, workdir, quality, audio_only)
        except Exception as e2:
            log.warning("plano B do X também falhou: %s", e2)
            raise e
    files = sorted(p for p in workdir.iterdir() if p.suffix.lower() in exts)
    log.info("yt-dlp em %.1fs: %s", time.monotonic() - t0, url)
    return files, _post_info(info, source, url)


# ---------------------------------------------------------------- plano B pro X

_UA = {"User-Agent": "Mozilla/5.0 (compatible; superchoquebot/1.0)"}


def _http_json(url: str) -> dict:
    import urllib.request
    with urllib.request.urlopen(urllib.request.Request(url, headers=_UA), timeout=20) as r:
        return json.loads(r.read().decode())


def _http_download(url: str, dest: Path, cb=None) -> None:
    import urllib.request
    with urllib.request.urlopen(urllib.request.Request(url, headers=_UA), timeout=60) as r, dest.open("wb") as f:
        total = int(r.headers.get("Content-Length") or 0)
        done = 0
        while True:
            b = r.read(1 << 20)
            if not b:
                break
            f.write(b)
            done += len(b)
            if cb and total:
                cb(done / total)


def _x_videos_from_apis(status_id: str) -> tuple[list[dict], dict]:
    """[(url, height)] dos vídeos + texto/autor, pelo fxtwitter e, se falhar, vxtwitter."""
    errors = []
    try:
        t = _http_json(f"https://api.fxtwitter.com/status/{status_id}").get("tweet") or {}
        vids = [{"url": v["url"], "height": v.get("height") or 0, "duration": float(v.get("duration") or 0)}
                for v in (t.get("media") or {}).get("videos", []) if v.get("url")]
        if vids:
            author = (t.get("author") or {}).get("screen_name", "")
            return vids, {"text": t.get("text", ""), "author": author}
    except Exception as e:
        errors.append(f"fx: {e}")
    try:
        t = _http_json(f"https://api.vxtwitter.com/Twitter/status/{status_id}")
        vids = [{"url": m["url"], "height": (m.get("size") or {}).get("height") or 0}
                for m in t.get("media_extended", []) if m.get("type") in ("video", "gif") and m.get("url")]
        if vids:
            return vids, {"text": t.get("text", ""), "author": t.get("user_screen_name", "")}
    except Exception as e:
        errors.append(f"vx: {e}")
    raise RuntimeError("sem vídeo nas APIs: " + "; ".join(errors))


def x_meta(url: str) -> dict:
    """Duração (s) de cada vídeo, autor e data do post do X, pelo fxtwitter. {} se não der."""
    m = re.search(r"/status/(\d+)", url)
    if not m:
        return {}
    try:
        t = _http_json(f"https://api.fxtwitter.com/status/{m.group(1)}").get("tweet") or {}
    except Exception:
        return {}
    vids = (t.get("media") or {}).get("videos", [])
    return {"durs": [float(v.get("duration") or 0) for v in vids],
            "author": (t.get("author") or {}).get("screen_name", ""),
            "ts": t.get("created_timestamp") or 0}


def _x_fallback(url: str, workdir: Path, quality: str, audio_only: bool, prog=None) -> tuple[list[Path], dict]:
    prog = prog or (lambda *a: None)
    from progress import ffmpeg_run
    m = re.search(r"/status/(\d+)", url)
    if not m:
        raise RuntimeError("link sem id do post")
    vids, meta = _x_videos_from_apis(m.group(1))
    files = []
    parts = False
    for i, v in enumerate(vids):
        if audio_only:
            # tira o áudio direto do link: não baixa o vídeo inteiro (3h de vídeo = GBs no disco)
            mp3 = workdir / f"x_{i}.mp3"
            ffmpeg_run(["ffmpeg", "-v", "error", "-y", "-i", v["url"], "-vn", "-c:a", "libmp3lame",
                        "-b:a", "192k", str(mp3)], v.get("duration") or 0,
                       lambda f: prog("🎵 Tirando o áudio direto do link…", f))
            files.append(mp3)
            break  # áudio: só o primeiro vídeo
        size = _http_size(v["url"])
        free = shutil.disk_usage(workdir).free
        if size and free < size * 1.05:
            raise DiskFull(f"precisa de {size / 2**30:.1f} GB livres, tem {free / 2**30:.1f}")
        if size > MAX_BYTES:
            # vídeo enorme: fatia direto do link em episódios (sem baixar o original inteiro antes)
            prog("✂️ Fatiando em episódios direto do link…", 0.0)
            files += _segment(v["url"], workdir / f"x_{i}_parts", size, _probe_url_duration(v["url"]),
                              cb=lambda f: prog("✂️ Fatiando em episódios direto do link…", f))
            parts = True
            continue
        f = workdir / f"x_{i}.mp4"
        label = "⏬ Baixando…" if len(vids) == 1 else f"⏬ Baixando vídeo {i + 1}/{len(vids)}…"
        _http_download(v["url"], f, lambda fr, label=label: prog(label, fr))
        files.append(f)
    text = re.sub(r"\s*https://t\.co/\w+\s*$", "", meta.get("text") or "").strip()
    handle = f"@{meta['author']}" if meta.get("author") else ""
    post = {"text": text, "author": handle, "url": url,
            "title": text.split("\n")[0][:80] or f"Vídeo de {handle or 'X'}"}
    if parts:
        post["parts"] = True
    return files, post


def _http_size(url: str) -> int:
    import urllib.request
    try:
        req = urllib.request.Request(url, headers=_UA, method="HEAD")
        with urllib.request.urlopen(req, timeout=20) as r:
            return int(r.headers.get("Content-Length") or 0)
    except Exception:
        return 0


def _probe_url_duration(url: str) -> float:
    out = subprocess.run(["ffprobe", "-v", "error", "-show_entries", "format=duration", "-of", "csv=p=0", url],
                         capture_output=True, text=True, timeout=120)
    return float(out.stdout.strip() or 0)


def _post_info(info: dict, source: str, url: str) -> dict:
    """Texto, autor e título do post, pra legenda e pro áudio."""
    entry = info
    if info.get("_type") == "playlist" and info.get("entries"):
        entry = next((e for e in info["entries"] if e), info)
    author = entry.get("uploader_id") or info.get("uploader_id") or ""
    if source == "x":
        text = (entry.get("description") or info.get("description") or "").strip()
        # o yt-dlp põe o link curto do próprio vídeo no fim do texto: tira
        text = re.sub(r"\s*https://t\.co/\w+\s*$", "", text)
        handle = f"@{author}" if author else ""
        title = text.split("\n")[0][:80] or f"Vídeo de {handle or 'X'}"
    elif source in ("tt", "ig"):
        # TikTok/Instagram: a descrição é a legenda do post; o título costuma vir cortado
        text = (entry.get("description") or entry.get("title") or "").strip()
        user = entry.get("uploader_id") or entry.get("uploader") or entry.get("channel") or ""
        handle = f"@{user}" if user and not str(user).startswith("@") and not str(user).isdigit() else str(user)
        if source == "ig" and entry.get("uploader") and not entry.get("uploader_id"):
            handle = f"@{entry['uploader']}"
        name = "TikTok" if source == "tt" else "Instagram"
        title = text.split("\n")[0][:80] or f"Vídeo de {handle or name}"
    else:
        text = (entry.get("title") or "").strip()
        handle = entry.get("channel") or entry.get("uploader") or ""
        title = text or "YouTube Shorts"
    return {"text": text, "author": handle, "title": title, "url": url}


def make_caption(post: dict) -> str:
    """Legenda do Telegram (máx. 1024): texto do post + autor + link."""
    tail = "\n\n— " + " · ".join(x for x in (post.get("author"), post.get("url")) if x)
    room = 1024 - len(tail)
    text = post.get("text") or ""
    if len(text) > room:
        text = text[: room - 1].rstrip() + "…"
    return (text + tail).strip()


def video_meta(path: Path) -> dict:
    """Largura, altura e duração do vídeo (considerando rotação), pro Telegram não distorcer o player."""
    out = subprocess.run(
        ["ffprobe", "-v", "error", "-select_streams", "v:0",
         "-show_entries", "stream=width,height:stream_side_data=rotation:format=duration",
         "-of", "json", str(path)],
        capture_output=True, text=True,
    )
    try:
        info = json.loads(out.stdout)
        st = info["streams"][0]
        w, h = int(st["width"]), int(st["height"])
        rot = next((abs(int(sd.get("rotation", 0))) for sd in st.get("side_data_list", [])), 0)
        if rot in (90, 270):
            w, h = h, w
        dur = int(float(info.get("format", {}).get("duration", 0)))
        return {"width": w, "height": h, "duration": dur}
    except (ValueError, KeyError, IndexError):
        return {}


def make_thumb(path: Path) -> Path | None:
    """Miniatura (até 320px) pro preview do Telegram."""
    thumb = path.with_suffix(".thumb.jpg")
    r = subprocess.run(
        ["ffmpeg", "-v", "error", "-y", "-ss", "1", "-i", str(path), "-frames:v", "1",
         "-vf", "scale='if(gt(iw,ih),320,-2)':'if(gt(iw,ih),-2,320)'", "-q:v", "4", str(thumb)],
        capture_output=True,
    )
    return thumb if r.returncode == 0 and thumb.exists() and thumb.stat().st_size < 200_000 else None


def duration(path: Path) -> float:
    out = subprocess.run(
        ["ffprobe", "-v", "error", "-show_entries", "format=duration", "-of", "csv=p=0", str(path)],
        capture_output=True, text=True, check=True,
    )
    return float(out.stdout.strip() or 0)


SPLIT_MIN_SECONDS = float(os.environ.get("SPLIT_MIN_MINUTES", "15")) * 60  # vídeo longo: divide em vez de recomprimir


class DiskFull(Exception):
    pass


PART_SECONDS = float(os.environ.get("VIDEO_PART_MINUTES", "30")) * 60  # tamanho de cada "episódio"


def _segment(src: str, outdir: Path, size: int, dur: float, max_bytes: int = MAX_BYTES, cb=None) -> list[Path]:
    """Fatia em episódios de ~30 min (ou menos, se 30 min passar do limite) SEM recomprimir.
    src pode ser arquivo ou link. Corta nos keyframes; se alguma parte passar, fatia mais fino."""
    if dur <= 0:
        raise RuntimeError("não consegui ler a duração do vídeo")
    seg = min(PART_SECONDS, dur * (max_bytes * 0.85) / max(size, 1)) if size else PART_SECONDS
    for _ in range(4):
        shutil.rmtree(outdir, ignore_errors=True)
        outdir.mkdir(parents=True)
        from progress import ffmpeg_run
        ffmpeg_run(
            ["ffmpeg", "-v", "error", "-y", "-i", str(src), "-map", "0", "-c", "copy", "-f", "segment",
             "-segment_time", f"{seg:.2f}", "-reset_timestamps", "1",
             "-segment_format_options", "movflags=+faststart", str(outdir / "p%03d.mp4")], dur, cb)
        parts = sorted(outdir.glob("p*.mp4"))
        if parts and all(p.stat().st_size <= max_bytes for p in parts):
            return parts
        seg *= 0.66
    shutil.rmtree(outdir, ignore_errors=True)
    raise RuntimeError("não consegui fatiar em partes pequenas o bastante")


def split_video(path: Path, max_bytes: int = MAX_BYTES, cb=None) -> list[Path]:
    """Arquivo já baixado: fatia em episódios (ver _segment)."""
    return _segment(path, path.with_name(path.stem + "_parts"), path.stat().st_size, duration(path), max_bytes, cb)


def shrink(path: Path, cb=None) -> Path:
    """Recomprime pra caber em ~48 MB (2 passes de bitrate alvo)."""
    dur = duration(path)
    if dur <= 0:
        return path
    target_kbit = (MAX_BYTES * 8 / 1000) * 0.95 / dur
    audio_kbit = 96
    video_kbit = max(int(target_kbit - audio_kbit), 150)
    out = path.with_name(path.stem + "_small.mp4")
    base = ["ffmpeg", "-y", "-i", str(path), "-c:v", "libx264", "-preset", "veryfast",
            "-b:v", f"{video_kbit}k", "-vf", "scale='min(1280,iw)':-2"]
    passlog = str(path.with_name("ffpass"))
    from progress import ffmpeg_run
    ffmpeg_run(base + ["-pass", "1", "-passlogfile", passlog, "-an", "-f", "mp4", os.devnull],
               dur, cb, 0.0, 0.5)
    ffmpeg_run(base + ["-pass", "2", "-passlogfile", passlog, "-c:a", "aac", "-b:a", f"{audio_kbit}k",
                       "-movflags", "+faststart", str(out)], dur, cb, 0.5, 0.5)
    return out


# ---------------------------------------------------------------- cache de vídeo
# "<url>|<qualidade>" ou "<url>|audio" -> {"ids": [file_id, ...], "caption": ..., "post": {...}}
# O que já foi pro Telegram é reenviado pelo file_id, sem baixar de novo (instantâneo e sem tráfego).
# Também é o que faz o modo inline funcionar.

from config import DATA_DIR  # noqa: E402

CACHE_FILE = DATA_DIR / "video_cache_v3.json"  # v3: com legenda e qualidade na chave
CACHE_MAX = 2000
_cache: dict[str, dict] = {}


def _cache_load() -> None:
    global _cache
    try:
        _cache = json.loads(CACHE_FILE.read_text())
    except (FileNotFoundError, ValueError):
        _cache = {}


def cache_key(url: str, quality: str) -> str:
    return f"{url}|{quality}"


def cache_get(url: str) -> dict | None:
    if not _cache:
        _cache_load()
    return _cache.get(url)


def cache_put(url: str, entry: dict) -> None:
    if not entry or not entry.get("ids"):
        return
    if not _cache:
        _cache_load()
    _cache.pop(url, None)
    _cache[url] = entry
    while len(_cache) > CACHE_MAX:  # mais antigo sai (dict mantém ordem de inserção)
        _cache.pop(next(iter(_cache)))
    cache_save()


def cache_save() -> None:
    CACHE_FILE.parent.mkdir(parents=True, exist_ok=True)
    tmp = CACHE_FILE.with_suffix(".tmp")
    tmp.write_text(json.dumps(_cache))
    tmp.replace(CACHE_FILE)


def cache_drop(url: str) -> None:
    if _cache.pop(url, None) is not None:
        CACHE_FILE.write_text(json.dumps(_cache))


# ---------------------------------------------------------------- id curto pros botões
# callback_data do Telegram tem limite de 64 bytes: o botão leva um id curto do link.
LINKS_FILE = DATA_DIR / "links.json"
_links: dict[str, dict] = {}


def link_id(url: str, source: str) -> str:
    import hashlib
    lid = hashlib.sha1(url.encode()).hexdigest()[:12]
    if not _links:
        try:
            _links.update(json.loads(LINKS_FILE.read_text()))
        except (FileNotFoundError, ValueError):
            pass
    if lid not in _links:
        _links[lid] = {"url": url, "source": source}
        while len(_links) > 5000:
            _links.pop(next(iter(_links)))
        LINKS_FILE.parent.mkdir(parents=True, exist_ok=True)
        LINKS_FILE.write_text(json.dumps(_links))
    return lid


def link_get(lid: str) -> dict | None:
    if not _links:
        try:
            _links.update(json.loads(LINKS_FILE.read_text()))
        except (FileNotFoundError, ValueError):
            pass
    return _links.get(lid)
