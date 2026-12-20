import asyncio

import pytest

import breaker
import jobq
import users


@pytest.fixture(autouse=True)
def limpo():
    breaker.resume()
    yield
    breaker.resume()


def _call(endpoint, chat_id):
    async def cb(*a, **k):
        return {"ok": True}
    return asyncio.run(breaker.BreakerLimiter().process_request(cb, (), {}, endpoint, {"chat_id": chat_id}, None))


def test_pausado_bloqueia_todo_mundo_menos_admin():
    breaker.pause("teste")
    with pytest.raises(breaker.BotPaused):
        _call("sendVideo", 555)
    assert _call("sendMessage", users.ADMIN_ID) == {"ok": True}
    assert _call("getFile", 555) == {"ok": True}  # leitura passa
    breaker.resume()
    assert _call("sendVideo", 555) == {"ok": True}


def test_dispara_sozinho_com_flood(monkeypatch):
    monkeypatch.setattr(breaker, "MAX_PER_MIN", 5)

    async def no_alert(*a):
        pass
    monkeypatch.setattr(breaker, "_alert_admin", no_alert)
    for _ in range(5):
        _call("sendMessage", 777)
    with pytest.raises(breaker.BotPaused):
        _call("sendMessage", 777)
    assert breaker.is_paused() and "automático" in breaker.pause_reason()
    for _ in range(20):  # edições (progresso) não contam
        breaker.resume()
        _call("editMessageText", 777)
    assert not breaker.is_paused()


def test_pausar_cancela_tarefas_e_bloqueia_fila():
    ran = []

    async def lento(bot, p, resumed):
        await asyncio.sleep(5)
        ran.append(1)
    jobq.register("lento", lento)

    async def go():
        t = asyncio.get_running_loop().create_task(jobq.run("lento", None, {}))
        await asyncio.sleep(0.05)
        n = breaker.pause("teste")
        await asyncio.sleep(0.05)
        assert n >= 1 and t.cancelled() or t.done()
        await jobq.run("lento", None, {})  # pausado: nem começa
    asyncio.run(go())
    assert ran == [] and not jobq.pending()
    assert users.SETTINGS.get("paused") is True  # persiste
