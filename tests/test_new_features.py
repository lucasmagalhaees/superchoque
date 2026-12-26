import asyncio
import json
import types
from pathlib import Path

import pytest


# ---------------------------------------------------------------- cota
def test_cota_diaria_e_mensal():
    import stats
    import users
    users._move(300, "approved", "Cotado")
    users.set_quota(300, daily=2, monthly_mb=1)
    assert users.quota_block(300) is None
    stats.record(300, "x", 0)
    stats.record(300, "yt", 0)
    assert "limite de hoje" in users.quota_block(300)
    users.set_quota(300, daily=0)
    stats.record(300, "x", 2 * 1024 * 1024)
    assert "limite do mês" in users.quota_block(300)
    users.QUOTAS.pop("300")
    users.set_quota(None, daily=0, monthly_mb=0)
    assert users.quota_block(300) is None
    assert users.quota_block(users.ADMIN_ID) is None  # admin não tem cota


def test_preferencia_de_qualidade():
    import users
    users.set_pref(301, "quality", "480")
    assert users.get_pref(301, "quality") == "480"


# ---------------------------------------------------------------- fila persistente
def test_fila_retoma_tarefa_interrompida(data_dir):
    import jobq
    ran = []

    async def handler(bot, payload, resumed):
        ran.append((payload["n"], resumed))
    jobq.register("teste", handler)
    jid = jobq.add("teste", {"n": 1})  # simula: entrou na fila e o processo morreu
    assert jid in json.loads((data_dir / "jobs.json").read_text())

    async def go():
        assert await jobq.resume(bot=None) == 1
        await asyncio.sleep(0.05)
    asyncio.run(go())
    assert ran == [(1, True)]
    assert jid not in jobq.pending()


def test_fila_desiste_depois_de_3_tentativas():
    import jobq
    jobq.register("teste2", lambda *a: None)
    jid = jobq.add("teste2", {})
    jobq._jobs[jid]["attempts"] = 3
    asyncio.run(jobq.resume(bot=None))
    assert jid not in jobq.pending()


def test_run_tira_da_fila_mesmo_com_erro():
    import jobq

    async def boom(bot, payload, resumed):
        raise RuntimeError("x")
    jobq.register("boom", boom)
    with pytest.raises(RuntimeError):
        asyncio.run(jobq.run("boom", None, {}))
    assert not any(j["kind"] == "boom" for j in jobq.pending().values())


# ---------------------------------------------------------------- backup
def test_backup_e_restauracao(data_dir):
    import backup
    import users
    users._move(400, "approved", "Antes do backup")
    data, summary = backup.make_backup()
    assert summary["files"] >= 1
    users._move(400, None)
    assert 400 not in users.USERS["approved"]
    restored = backup.restore_backup(data)
    assert "users.json" in restored
    assert users.USERS["approved"][400] == "Antes do backup"  # recarregou em memória


def test_backup_rejeita_arquivo_estranho():
    import io
    import tarfile

    import backup
    buf = io.BytesIO()
    with tarfile.open(fileobj=buf, mode="w:gz") as tar:
        info = tarfile.TarInfo("../../etc/passwd")
        info.size = 1
        tar.addfile(info, io.BytesIO(b"x"))
    with pytest.raises(ValueError):
        backup.restore_backup(buf.getvalue())


# ---------------------------------------------------------------- envio com legenda / qualidade
class FakeMsg:
    def __init__(self, fid="FID"):
        self.video = types.SimpleNamespace(file_id=fid)
        self.audio = types.SimpleNamespace(file_id=fid)
        self.chat_id = 1
        self.message_id = 9


class FakeBot:
    def __init__(self):
        self.calls = []

    async def send_video(self, chat_id, video, **kw):
        self.calls.append(("video", video if isinstance(video, str) else "FILE", kw))
        return FakeMsg()

    async def send_audio(self, chat_id, audio, **kw):
        self.calls.append(("audio", audio if isinstance(audio, str) else "FILE", kw))
        return FakeMsg("AFID")

    async def send_chat_action(self, *a, **k):
        pass

    async def send_message(self, *a, **k):
        return FakeMsg()

    async def edit_message_text(self, *a, **k):
        pass

    async def delete_message(self, *a, **k):
        pass


def _fake_download(tmp_video: Path):
    def fake(url, workdir, source, quality="1080", audio_only=False, progress=None):
        ext = ".mp3" if audio_only else ".mp4"
        f = Path(workdir) / f"v{ext}"
        f.write_bytes(tmp_video.read_bytes() if not audio_only else b"ID3")
        return [f], {"text": "Texto do tweet", "author": "@autor", "title": "Texto do tweet", "url": url}
    return fake


def test_video_com_legenda_qualidade_e_cache(monkeypatch, tmp_path):
    import handlers
    vid = tmp_path / "in.mp4"
    vid.write_bytes(b"\x00" * 100)
    monkeypatch.setattr(handlers, "download", _fake_download(vid))
    monkeypatch.setattr(handlers, "video_meta", lambda f: {"width": 720, "height": 1280, "duration": 5})
    monkeypatch.setattr(handlers, "make_thumb", lambda f: None)
    bot = FakeBot()
    url = "https://x.com/a/status/777"
    asyncio.run(handlers.deliver(bot, 1, url, "x", 1, "480"))
    kind, payload, kw = bot.calls[-1]
    assert payload == "FILE" and kw["caption"].startswith("Texto do tweet") and kw["width"] == 720
    asyncio.run(handlers.deliver(bot, 1, url, "x", 1, "480"))  # 2ª vez: cache
    assert bot.calls[-1][1] == "FID" and "Texto do tweet" in bot.calls[-1][2]["caption"]
    asyncio.run(handlers.deliver(bot, 1, url, "x", 1, "720"))  # outra qualidade: baixa de novo
    assert bot.calls[-1][1] == "FILE"


def test_so_o_audio(monkeypatch, tmp_path):
    import handlers
    vid = tmp_path / "in.mp4"
    vid.write_bytes(b"\x00")
    monkeypatch.setattr(handlers, "download", _fake_download(vid))
    bot = FakeBot()
    p = {"chat_id": 1, "user_id": 1, "url": "https://x.com/a/status/888", "source": "x"}
    asyncio.run(handlers._job_audio(bot, p, False))
    kind, payload, kw = bot.calls[-1]
    assert kind == "audio" and kw["performer"] == "@autor"
    asyncio.run(handlers._job_audio(bot, p, False))
    assert bot.calls[-1][1] == "AFID"  # cache


# ---------------------------------------------------------------- painel web
def test_painel_web_login_e_acoes():
    from aiohttp import web as aweb
    from aiohttp.test_utils import TestClient, TestServer

    import users
    import web
    users._move(500, "pending", "Pedinte")

    async def run():
        app = aweb.Application()
        web.setup(app)
        async with TestClient(TestServer(app)) as c:
            r = await c.get("/admin", allow_redirects=False)
            assert r.status == 401
            link = web.login_link()
            path = link[link.index("/admin/login"):]
            r = await c.get(path, allow_redirects=False)
            assert r.status == 302
            cookie = r.cookies[web.COOKIE].value
            r2 = await c.get(path, allow_redirects=False)  # link de uso único
            assert r2.status == 401
            h = {"Cookie": f"{web.COOKIE}={cookie}"}
            for page in ("/admin", "/admin/users", "/admin/feeds"):
                r = await c.get(page, headers=h)
                assert r.status == 200, page
            r = await c.post("/admin/act", data={"a": "approve", "uid": "500"}, headers=h, allow_redirects=False)
            assert r.status == 302
            assert 500 in users.USERS["approved"]
            r = await c.post("/admin/act", data={"a": "perm", "uid": "500", "kind": "yt"}, headers=h,
                             allow_redirects=False)
            assert not users.can(500, "yt")
            r = await c.post("/admin/act", data={"a": "quota", "uid": "500", "daily": "10", "monthly": "1024"},
                             headers=h, allow_redirects=False)
            assert users.get_quota(500) == {"daily": 10, "monthly_mb": 1024}
            forged = {"Cookie": f"{web.COOKIE}=sess.9999999999.abc.deadbeef"}
            r = await c.get("/admin", headers=forged)
            assert r.status == 401
    asyncio.run(run())


def test_botao_mandar_em_outro_chat_e_inline_com_qualidade(monkeypatch):
    import handlers
    import downloader
    kb = handlers._video_kb(1, "https://x.com/a/status/55", "x", "720")
    share = kb.inline_keyboard[0][0]
    assert share.switch_inline_query_chosen_chat.query == "https://x.com/a/status/55 #720"
    assert share.switch_inline_query_chosen_chat.allow_group_chats

    downloader.cache_put("https://x.com/a/status/55|720", {"ids": ["VID720"], "caption": "cap", "post": {}})
    answers = []

    class IQ:
        query = "https://x.com/a/status/55 #720"
        from_user = types.SimpleNamespace(id=1)

        async def answer(self, res, **k):
            answers.append(res)
    asyncio.run(handlers.on_inline(types.SimpleNamespace(inline_query=IQ()), types.SimpleNamespace(bot=None)))
    assert answers[0][0].video_file_id == "VID720" and answers[0][0].caption == "cap"


def test_legenda_configuravel(monkeypatch, tmp_path):
    import handlers
    import users
    vid = tmp_path / "in.mp4"
    vid.write_bytes(b"\x00" * 10)
    monkeypatch.setattr(handlers, "download", _fake_download(vid))
    monkeypatch.setattr(handlers, "video_meta", lambda f: {})
    monkeypatch.setattr(handlers, "make_thumb", lambda f: None)
    url = "https://x.com/a/status/4242"
    bot = FakeBot()
    users.set_pref(1, "caption", "none")
    asyncio.run(handlers.deliver(bot, 1, url, "x", 1, "720"))
    assert bot.calls[-1][2]["caption"] is None
    users.set_pref(1, "caption", "link")
    asyncio.run(handlers.deliver(bot, 1, url, "x", 1, "720"))  # do cache
    assert bot.calls[-1][2]["caption"] == url
    users.set_pref(1, "caption", "full")
    asyncio.run(handlers.deliver(bot, 1, url, "x", 1, "720"))
    assert bot.calls[-1][2]["caption"].startswith("Texto do tweet")
    text, kb = handlers.settings_page(1)
    assert "Legenda" in text and any(r[0].callback_data == "uc:none" for r in kb.inline_keyboard)
