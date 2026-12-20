import asyncio

import jobq
import users
from config import ADMIN_ID, COOLDOWN


def test_rate_por_usuario_e_admin_sem_limite():
    assert users.rate_seconds(ADMIN_ID) == 0
    assert users.rate_seconds(9911) == COOLDOWN
    users.set_rate(9911, 30)
    assert users.rate_seconds(9911) == 30
    users.set_rate(9911, 0)
    assert users.rate_seconds(9911) == 0
    users.set_rate(9911, None)
    assert users.rate_seconds(9911) == COOLDOWN


def test_fila_limita_simultaneos(monkeypatch):
    monkeypatch.setattr(jobq, "_slots", None)
    monkeypatch.setattr(jobq, "WORKERS", 2)
    state = {"now": 0, "max": 0}
    edits = []

    async def trabalho(bot, p, resumed):
        state["now"] += 1
        state["max"] = max(state["max"], state["now"])
        await asyncio.sleep(0.02)
        state["now"] -= 1
    jobq.register("video", trabalho)

    class Bot:
        async def edit_message_text(self, t, *a):
            edits.append(t)

    async def go():
        await asyncio.gather(*(jobq.run("video", Bot(), {"chat_id": 1, "status_id": i}) for i in range(6)))
    asyncio.run(go())
    assert state["max"] == 2 and not jobq.pending()
    assert any("Na fila" in e for e in edits) and any("Sua vez" in e for e in edits)
