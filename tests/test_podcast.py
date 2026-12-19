import asyncio
import time
from xml.dom import minidom

import pytest

import podcast


@pytest.fixture(autouse=True)
def fresh_state(data_dir):
    podcast._state = {"tokens": {}, "episodes": {}, "settings": {}, "user_settings": {}, "owners": {}}
    (podcast.MEDIA_DIR / "7").mkdir(parents=True, exist_ok=True)
    yield


def _ep(eid, ts=None, **kw):
    (podcast.MEDIA_DIR / "7" / f"{eid}.mp3").write_bytes(b"x" * 10)
    e = {"id": eid, "title": eid, "file": f"{eid}.mp3", "mime": "audio/mpeg", "size": 10,
         "duration": 60, "ts": ts or time.time()}
    e.update(kw)
    podcast._state["episodes"].setdefault("7", []).append(e)
    return e


def test_titulo_tag_vence_nome_e_legenda():
    assert podcast.pick_title("legenda", {"title": "Ep 42"}, "x.mp3", None) == "Ep 42"
    assert podcast.pick_title("legenda", {}, "Flow_Podcast_-_Ep_900.mp3", None) == "Flow Podcast - Ep 900"
    assert podcast.pick_title("legenda", {}, "", None) == "legenda"


def test_prazo_por_usuario_e_fixado_nao_some():
    old = time.time() - 10 * 86400
    _ep("a", ts=old)
    _ep("b", ts=old, pinned=True)
    _ep("c")
    podcast.set_ttl_days(7, 7)
    assert podcast.ttl_days(8) == 7  # outro usuário: padrão
    ids = [e["id"] for e in podcast._state["episodes"]["7"]]
    assert ids == ["b", "c"]


def test_sem_prazo_nao_apaga():
    _ep("a", ts=time.time() - 999 * 86400)
    podcast.set_ttl_days(7, 0)
    assert podcast.cleanup() == 0


def test_limite_respeita_fixados(monkeypatch):
    monkeypatch.setattr(podcast, "MAX_EPISODES", 2)
    _ep("old", pinned=True)
    _ep("mid")
    _ep("new")
    podcast.prune(7)
    assert [e["id"] for e in podcast._state["episodes"]["7"]] == ["old", "new"]


def test_renomear_fixar_apagar():
    _ep("a")
    assert podcast.rename_episode(7, "a", "  Novo nome ")
    assert podcast.get_episode(7, "a")["title"] == "Novo nome"
    assert podcast.toggle_pin(7, "a") is True
    assert podcast.expires_in_days(7, podcast.get_episode(7, "a")) is None
    assert podcast.delete_episode(7, "a")
    assert podcast.get_episode(7, "a") is None
    assert not (podcast.MEDIA_DIR / "7" / "a.mp3").exists()


def test_repetido():
    _ep("a", src="UNIQ", sha="abc")
    assert podcast._find_dup("7", "src", "UNIQ")
    assert podcast._find_dup("7", "sha", "abc")
    assert not podcast._find_dup("8", "sha", "abc")


def test_rss_valido_com_nome_do_usuario():
    _ep("a", title="Ep <1> & tal")
    podcast._state["owners"]["7"] = "@fulano"
    tok = podcast._token(7)
    xml = podcast._rss("7", tok, "@fulano")
    doc = minidom.parseString(xml)
    assert doc.getElementsByTagName("title")[0].firstChild.data == "Feed de @fulano"
    assert "Ep <1> & tal" in [t.firstChild.data for t in doc.getElementsByTagName("title")]


def test_lock_um_aparelho(monkeypatch):
    from aiohttp import web
    from aiohttp.test_utils import TestClient, TestServer

    _ep("a")
    tok = podcast._token(7)
    podcast._state["user_settings"]["7"] = {"single_device": True}
    monkeypatch.setattr(podcast, "_active", {})

    async def run():
        app = web.Application()
        app.router.add_get("/media/{token}/{fname}", podcast.http_media)
        async with TestClient(TestServer(app)) as c:
            url = f"/media/{tok}/a.mp3"
            r1 = await c.get(url, headers={"User-Agent": "PocketCasts", "Fly-Client-IP": "1.1.1.1"})
            r2 = await c.get(url, headers={"User-Agent": "PocketCasts", "Fly-Client-IP": "2001:db8::1"})
            r3 = await c.get(url, headers={"User-Agent": "Overcast", "Fly-Client-IP": "9.9.9.9"})
            r4 = await c.get("/media/errado/a.mp3")
            return r1.status, r2.status, r3.status, r4.status
    assert asyncio.run(run()) == (200, 200, 403, 404)


def test_otimizar_audio(tmp_path):
    import shutil
    import subprocess
    if not shutil.which("ffmpeg"):
        pytest.skip("sem ffmpeg")
    src = tmp_path / "in.mp3"
    subprocess.run(["ffmpeg", "-v", "error", "-f", "lavfi", "-i", "sine", "-t", "20", "-b:a", "192k", str(src)],
                   check=True)
    seen = []
    out = podcast.optimize_audio(src, tmp_path, seen.append)
    assert out.stat().st_size < src.stat().st_size / 2
    assert seen and seen[-1] > 0.9
    assert abs(podcast.probe_duration(out) - 20) < 1


def test_capa_do_usuario_e_fallback_do_bot():
    _ep("a")
    tok = podcast._token(7)
    cov = podcast.USER_COVERS_DIR / "7.jpg"
    cov.unlink(missing_ok=True)
    podcast.COVER_FILE.parent.mkdir(parents=True, exist_ok=True)
    podcast.COVER_FILE.write_bytes(b"bot")
    assert "/cover.jpg" in podcast._rss("7", tok, "@fulano")
    cov.parent.mkdir(parents=True, exist_ok=True)
    cov.write_bytes(b"user")
    assert f"/cover/{tok}.jpg" in podcast._rss("7", tok, "@fulano")
