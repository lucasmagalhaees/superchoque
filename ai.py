"""📝 Transcrição + resumo dos episódios do feed, e ❓ perguntas sobre o episódio.

Liga sozinho quando os secrets existem:
- TRANSCRIBE_API_KEY: chave de uma API de Whisper compatível com a da OpenAI. Padrão: Groq
  (TRANSCRIBE_BASE_URL=https://api.groq.com/openai/v1, modelo whisper-large-v3-turbo; barato e rápido).
- ANTHROPIC_API_KEY (opcional): resumo/perguntas com Claude (SUMMARY_MODEL, padrão claude-haiku-5-5).
  Sem ela, usa o chat da mesma API do Whisper (LLM_MODEL, padrão llama-3.3-70b-versatile no Groq)."""
import asyncio
import json
import logging
import os
import re
import subprocess
import tempfile
from pathlib import Path

import aiohttp

log = logging.getLogger("x-video-bot.ai")

TRANSCRIBE_API_KEY = os.environ.get("TRANSCRIBE_API_KEY", "")
TRANSCRIBE_BASE_URL = os.environ.get("TRANSCRIBE_BASE_URL", "https://api.groq.com/openai/v1").rstrip("/")
TRANSCRIBE_MODEL = os.environ.get("TRANSCRIBE_MODEL", "whisper-large-v3-turbo")
ANTHROPIC_API_KEY = os.environ.get("ANTHROPIC_API_KEY", "")
SUMMARY_MODEL = os.environ.get("SUMMARY_MODEL", "claude-haiku-5-5")
LLM_MODEL = os.environ.get("LLM_MODEL", "llama-3.3-70b-versatile")

CHUNK_SECONDS = 20 * 60          # pedaços de 20 min (cabe com folga no limite de 25 MB da API)
MAX_CONTEXT_CHARS = 150_000      # transcrição enviada pro LLM (o resto é cortado)


def enabled() -> bool:
    return bool(TRANSCRIBE_API_KEY)


def llm_enabled() -> bool:
    return bool(ANTHROPIC_API_KEY or TRANSCRIBE_API_KEY)


# ---------------------------------------------------------------- transcrição

def _prepare_chunks(src: Path, workdir: Path) -> list[Path]:
    """MP3 mono 16 kHz 32 kbps em pedaços de 20 min (leve pra subir)."""
    pattern = workdir / "chunk_%03d.mp3"
    subprocess.run(
        ["ffmpeg", "-v", "error", "-y", "-i", str(src), "-vn", "-ac", "1", "-ar", "16000", "-b:a", "32k",
         "-f", "segment", "-segment_time", str(CHUNK_SECONDS), "-reset_timestamps", "1", str(pattern)],
        check=True, capture_output=True)
    return sorted(workdir.glob("chunk_*.mp3"))


async def _transcribe_chunk(session: aiohttp.ClientSession, path: Path) -> str:
    form = aiohttp.FormData()
    form.add_field("model", TRANSCRIBE_MODEL)
    form.add_field("response_format", "text")
    form.add_field("file", path.read_bytes(), filename=path.name, content_type="audio/mpeg")
    async with session.post(f"{TRANSCRIBE_BASE_URL}/audio/transcriptions", data=form,
                            headers={"Authorization": f"Bearer {TRANSCRIBE_API_KEY}"}) as r:
        body = await r.text()
        if r.status != 200:
            raise RuntimeError(f"transcrição falhou ({r.status}): {body[:200]}")
        return body.strip()


async def transcribe(src: Path, progress=None) -> str:
    workdir = Path(tempfile.mkdtemp(prefix="stt_"))
    try:
        chunks = await asyncio.to_thread(_prepare_chunks, src, workdir)
        parts = []
        async with aiohttp.ClientSession(timeout=aiohttp.ClientTimeout(total=600)) as s:
            for i, c in enumerate(chunks):
                parts.append(await _transcribe_chunk(s, c))
                if progress:
                    await progress((i + 1) / len(chunks))
        return "\n".join(parts)
    finally:
        import shutil
        shutil.rmtree(workdir, ignore_errors=True)


# ---------------------------------------------------------------- LLM

async def _chat(system: str, user: str, max_tokens: int = 1500) -> str:
    async with aiohttp.ClientSession(timeout=aiohttp.ClientTimeout(total=180)) as s:
        if ANTHROPIC_API_KEY:
            async with s.post("https://api.anthropic.com/v1/messages", headers={
                    "x-api-key": ANTHROPIC_API_KEY, "anthropic-version": "2023-06-01",
                    "content-type": "application/json"}, json={
                    "model": SUMMARY_MODEL, "max_tokens": max_tokens, "system": system,
                    "messages": [{"role": "user", "content": user}]}) as r:
                data = await r.json()
                if r.status != 200:
                    raise RuntimeError(f"LLM falhou ({r.status}): {str(data)[:200]}")
                return "".join(b.get("text", "") for b in data.get("content", []))
        async with s.post(f"{TRANSCRIBE_BASE_URL}/chat/completions",
                          headers={"Authorization": f"Bearer {TRANSCRIBE_API_KEY}"}, json={
                              "model": LLM_MODEL, "max_tokens": max_tokens,
                              "messages": [{"role": "system", "content": system},
                                           {"role": "user", "content": user}]}) as r:
            data = await r.json()
            if r.status != 200:
                raise RuntimeError(f"LLM falhou ({r.status}): {str(data)[:200]}")
            return data["choices"][0]["message"]["content"]


SUMMARY_SYSTEM = (
    "Você resume episódios de podcast em português do Brasil, de forma direta. Responda SÓ com JSON válido: "
    '{"resumo": "3 a 6 frases", "topicos": ["tópico curto", ...até 8], '
    '"capitulos": [{"inicio": "mm:ss aproximado", "titulo": "..."}, ...até 10]}. '
    "Os capítulos são aproximados pela posição no texto; se não der pra estimar, deixe a lista vazia.")


def _parse_json(text: str) -> dict:
    m = re.search(r"\{.*\}", text, re.S)
    if not m:
        return {"resumo": text.strip()[:1500], "topicos": [], "capitulos": []}
    try:
        return json.loads(m.group(0))
    except ValueError:
        return {"resumo": text.strip()[:1500], "topicos": [], "capitulos": []}


async def summarize(title: str, transcript: str, duration_s: int = 0) -> dict:
    user = (f"Título: {title}\nDuração: ~{duration_s // 60} min\n\nTranscrição:\n"
            f"{transcript[:MAX_CONTEXT_CHARS]}")
    return _parse_json(await _chat(SUMMARY_SYSTEM, user))


async def ask(title: str, transcript: str, question: str) -> str:
    system = ("Responda perguntas sobre um episódio de podcast usando SÓ a transcrição. "
              "Português do Brasil, direto, no máximo 8 frases. Se a transcrição não responder, diga isso.")
    user = f"Título: {title}\n\nTranscrição:\n{transcript[:MAX_CONTEXT_CHARS]}\n\nPergunta: {question}"
    return (await _chat(system, user, max_tokens=800)).strip()


def format_summary(title: str, s: dict) -> str:
    out = [f"📝 {title}", "", s.get("resumo", "").strip()]
    if s.get("topicos"):
        out += ["", "Tópicos:"] + [f"• {t}" for t in s["topicos"][:8]]
    if s.get("capitulos"):
        out += ["", "Capítulos (aprox.):"] + [f"{c.get('inicio', '')} {c.get('titulo', '')}".strip()
                                               for c in s["capitulos"][:10]]
    return "\n".join(out)[:4000]
