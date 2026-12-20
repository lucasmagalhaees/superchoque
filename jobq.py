"""Fila persistente: tarefa em andamento fica salva no volume e é retomada se o bot reiniciar (deploy etc.)."""
import asyncio
import json
import logging
import time
import uuid

from config import DATA_DIR

log = logging.getLogger("x-video-bot.jobq")

JOBS_FILE = DATA_DIR / "jobs.json"
MAX_ATTEMPTS = 3           # depois disso desiste (evita loop se a tarefa derruba o bot)
MAX_AGE = 24 * 3600        # tarefa com mais de 1 dia não é retomada

_jobs: dict[str, dict] = {}
_handlers: dict = {}       # kind -> async fn(bot, payload, resumed: bool)
_running: set = set()      # tasks rodando agora (pro circuit breaker cancelar)
_loaded = False


def _load() -> None:
    global _jobs, _loaded
    try:
        _jobs = json.loads(JOBS_FILE.read_text())
    except (FileNotFoundError, ValueError):
        _jobs = {}
    _loaded = True


def _save() -> None:
    JOBS_FILE.parent.mkdir(parents=True, exist_ok=True)
    tmp = JOBS_FILE.with_suffix(".tmp")
    tmp.write_text(json.dumps(_jobs, ensure_ascii=False))
    tmp.replace(JOBS_FILE)


def register(kind: str, fn) -> None:
    _handlers[kind] = fn


def add(kind: str, payload: dict) -> str:
    if not _loaded:
        _load()
    jid = uuid.uuid4().hex[:10]
    _jobs[jid] = {"kind": kind, "payload": payload, "attempts": 1, "created": time.time()}
    _save()
    return jid


def done(jid: str | None) -> None:
    if jid and _jobs.pop(jid, None) is not None:
        _save()


def pending() -> dict[str, dict]:
    if not _loaded:
        _load()
    return dict(_jobs)


async def run(kind: str, bot, payload: dict) -> None:
    """Registra a tarefa, roda e tira da fila no fim (deu certo ou falhou de vez).
    Se o processo morrer no meio, ela fica no arquivo e o resume() roda de novo."""
    import breaker
    if breaker.is_paused():
        return  # ⛔ bot pausado: não começa nada
    jid = add(kind, payload)
    task = asyncio.current_task()
    _running.add(task)
    try:
        await _handlers[kind](bot, payload, False)
    finally:
        _running.discard(task)
        done(jid)


def cancel_all() -> int:
    """⛔ Circuit breaker: cancela tudo que tá rodando (menos quem chamou) e esvazia a fila."""
    me = None
    try:
        me = asyncio.current_task()
    except RuntimeError:
        pass
    n = 0
    for t in list(_running):
        if t is not me and not t.done():
            t.cancel()
            n += 1
    if not _loaded:
        _load()
    _jobs.clear()
    _save()
    return n


async def resume(bot) -> int:
    """Chamado quando o bot sobe: retoma o que ficou pela metade."""
    import breaker
    if breaker.is_paused():
        log.warning("bot pausado: não retomo tarefas")
        return 0
    jobs = pending()
    n = 0
    for jid, job in jobs.items():
        fn = _handlers.get(job["kind"])
        too_old = time.time() - job.get("created", 0) > MAX_AGE
        if not fn or too_old or job.get("attempts", 1) >= MAX_ATTEMPTS:
            log.warning("descartando tarefa %s (%s)", jid, job["kind"])
            done(jid)
            continue
        job["attempts"] = job.get("attempts", 1) + 1
        _save()
        n += 1

        async def _go(jid=jid, job=job, fn=fn):
            task = asyncio.current_task()
            _running.add(task)
            try:
                await fn(bot, job["payload"], True)
            except Exception:
                log.exception("falha ao retomar %s", jid)
            finally:
                _running.discard(task)
                done(jid)
        asyncio.get_running_loop().create_task(_go())
    if n:
        log.info("retomando %d tarefa(s) interrompida(s)", n)
    return n
