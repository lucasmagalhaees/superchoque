import asyncio

import pytest
from aiohttp import web
from aiohttp.test_utils import TestClient, TestServer

import podcast
import tv


def _ep(key, i, dur=600, season=1):
    d = podcast.MEDIA_DIR / key
    d.mkdir(parents=True, exist_ok=True)
    (d / f"e{i}.mp4").write_bytes(b"x")
    ep = {"id": f"{key}e{i}", "title": f"T{season}E{i} · Episódio {i}", "file": f"e{i}.mp4", "mime": "video/mp4",
          "size": 1, "duration": dur, "ts": 1000 + i, "season": season, "episode": i}
    podcast._state["episodes"].setdefault(key, []).append(ep)
    return ep


def test_urls_bonitas_e_continuar():
    uid = 7100
    s = podcast.create_feed(uid, "Bíblia em Anime", "series")
    s2 = podcast.create_feed(uid, "Bíblia em Anime", "series")
    e1, e2 = _ep(s, 1), _ep(s, 2)
    sl = tv.slugs(uid)
    assert sl["biblia-em-anime"] == s and sl["biblia-em-anime-2"] == s2
    assert tv.series_url(s).endswith("/serie/biblia-em-anime")
    tv.save_progress(uid, s, e2["id"], 300, 600)
    tv.save_progress(uid, s, e1["id"], 590, 600)  # terminou
    cont = tv.continue_list(uid)
    assert [c["ep"]["id"] for c in cont] == [e2["id"]]
    home = tv.home_html(uid)
    assert "Continuar assistindo" in home and "Bíblia em Anime" in home and "falta 5 min" in home
    page = tv.series_html(uid, s, start=e2["id"])
    assert f'"{e2["id"]}": 300' in page.replace(".0", "") and '"start": "' in page
    podcast.set_series_opt(s, public=True)
    assert tv.series_url(s).endswith("/s/biblia-em-anime")


def test_rotas(tmp_path):
    uid = 7200
    s = podcast.create_feed(uid, "Lost", "series")
    e = _ep(s, 1)
    home = tv.home_token(uid)

    async def go():
        app = web.Application()
        tv.setup(app)
        async with TestClient(TestServer(app)) as c:
            assert (await c.get(f"/tv/{home}")).status == 200
            assert (await c.get(f"/tv/{home}/lost")).status == 200
            assert (await c.get("/tv/errado/lost")).status == 404
            r = await c.post(f"/tv/{home}/p", json={"feed": s, "ep": e["id"], "t": 42, "dur": 600})
            assert r.status == 200
            r = await c.post(f"/tv/{home}/p", json={"feed": "999.x", "ep": e["id"], "t": 1})
            assert r.status == 403
    asyncio.run(go())
    assert tv._prog(uid)[e["id"]]["t"] == 42


@pytest.mark.parametrize("name,slug", [("Ação & Reação!", "acao-reacao"), ("", "feed")])
def test_slugify(name, slug):
    assert tv.slugify(name) == slug


def test_login_pelo_telegram_sem_chave_na_url():
    import types
    uid = 7300
    s = podcast.create_feed(uid, "Conan", "series")
    _ep(s, 1)

    async def go():
        app = web.Application()
        tv.setup(app)
        async with TestClient(TestServer(app)) as c:
            r = await c.get("/", headers={"User-Agent": "Mozilla (Windows) Chrome"})
            html = await r.text()
            assert "Entrar com o Telegram" in html and "<svg" in html
            code = html.split('const code="')[1].split('"')[0]
            assert (await c.get(f"/login/{code}")).status == 202        # esperando o ✅
            assert (await c.get("/serie/conan", allow_redirects=False)).status == 302  # sem login
            # ✅ no bot
            q = types.SimpleNamespace(data=f"tvok:{code}")
            done = []

            async def answer(*a, **k):
                done.append(a)

            async def edit(t, **k):
                done.append(t)
            q.answer, q.edit_message_text = answer, edit
            await tv.on_login_button(types.SimpleNamespace(callback_query=q,
                                                           effective_user=types.SimpleNamespace(id=uid)), None)
            r = await c.get(f"/login/{code}")
            assert r.status == 200 and "tvs" in r.cookies
            c.session.cookie_jar.update_cookies({"tvs": r.cookies["tvs"].value})
            home = await (await c.get("/")).text()
            assert "Minhas séries" in home and "/serie/conan" in home and "/tv/" not in home
            assert (await c.get("/serie/conan")).status == 200
            r = await c.post("/p", json={"feed": s, "ep": f"{s}e1", "t": 77, "dur": 600})
            assert r.status == 200
            assert (await c.get(f"/login/{code}")).status == 410           # código só vale uma vez
    asyncio.run(go())
    assert tv._prog(uid)[f"{s}e1"]["t"] == 77
    assert len(tv.user_sessions(uid)) == 1 and tv.revoke_all(uid) == 1


def test_link_magico_do_telegram_ja_entra_logado():
    uid = 7400
    s = podcast.create_feed(uid, "Lives", "series")
    _ep(s, 1)
    link = tv.magic_link(uid, "/serie/lives")
    path = link.replace(podcast.PUBLIC_URL, "")

    async def go():
        app = web.Application()
        tv.setup(app)
        async with TestClient(TestServer(app)) as c:
            r = await c.get(path, allow_redirects=False)
            assert r.status == 302 and r.headers["Location"] == "/serie/lives" and "tvs" in r.cookies
            c.session.cookie_jar.update_cookies({"tvs": r.cookies["tvs"].value})
            assert (await c.get("/serie/lives")).status == 200
            r2 = await c.get(path, allow_redirects=False)          # vale uma vez só
            assert r2.status == 302 and r2.headers["Location"] == "/" and "tvs" not in r2.cookies
    asyncio.run(go())
