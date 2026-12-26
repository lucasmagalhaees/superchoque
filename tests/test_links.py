from downloader import find_links


def test_x_links_normalizados():
    links = find_links("olha https://fxtwitter.com/fulano/status/123?s=20 e https://x.com/b/status/9")
    assert links == [("x", "https://x.com/fulano/status/123"), ("x", "https://x.com/b/status/9")]


def test_shorts_sim_youtube_normal_nao():
    text = ("https://youtube.com/shorts/abcDEF12345?si=x "
            "https://www.youtube.com/watch?v=abcDEF12345 https://youtu.be/abcDEF12345")
    assert find_links(text) == [("yt", "https://www.youtube.com/shorts/abcDEF12345")]


def test_ordem_de_aparicao():
    links = find_links("https://youtube.com/shorts/aaaaaaaaaaa https://twitter.com/a/status/1")
    assert [s for s, _ in links] == ["yt", "x"]


def test_cache(data_dir):
    import downloader
    downloader.cache_put("u1|720", {"ids": ["f1", "f2"], "caption": "c"})
    assert downloader.cache_get("u1|720")["ids"] == ["f1", "f2"]
    downloader.cache_drop("u1|720")
    assert downloader.cache_get("u1|720") is None


def test_legenda_e_info_do_tweet():
    import downloader
    info = {"_type": "playlist", "entries": [{"description": "Olha isso aqui\nkkk https://t.co/abc123",
                                               "uploader_id": "fulano"}]}
    post = downloader._post_info(info, "x", "https://x.com/fulano/status/1")
    assert post["text"] == "Olha isso aqui\nkkk" and post["author"] == "@fulano"
    cap = downloader.make_caption(post)
    assert cap.endswith("— @fulano · https://x.com/fulano/status/1")
    long = downloader.make_caption({"text": "a" * 2000, "author": "@x", "url": "u"})
    assert len(long) <= 1024 and "…" in long


def test_id_curto_do_link():
    import downloader
    lid = downloader.link_id("https://x.com/a/status/9", "x")
    assert len(lid) == 12 and downloader.link_get(lid)["url"] == "https://x.com/a/status/9"


def test_formato_por_qualidade():
    import downloader
    assert "height<=480" in downloader._video_format("x", "480")
    assert "avc1" in downloader._video_format("yt", "720")


def test_plano_b_do_x_quando_yt_dlp_falha(monkeypatch, tmp_path):
    import yt_dlp

    import downloader

    class Boom:
        def __init__(self, *a, **k):
            pass

        def __enter__(self):
            return self

        def __exit__(self, *a):
            return False

        def extract_info(self, *a, **k):
            raise yt_dlp.utils.DownloadError("No video could be found in this tweet")

    monkeypatch.setattr(downloader.yt_dlp, "YoutubeDL", Boom)

    def fake_json(url):
        assert "api.fxtwitter.com/status/2134064527125750196" in url
        return {"tweet": {"text": "quando ela tá irritada https://t.co/xyz",
                          "author": {"screen_name": "ms4nt1cz"},
                          "media": {"videos": [{"url": "https://video.twimg.com/a.mp4", "height": 1280}]}}}
    monkeypatch.setattr(downloader, "_http_json", fake_json)
    monkeypatch.setattr(downloader, "_http_download", lambda u, dest, cb=None: dest.write_bytes(b"mp4"))
    url = "https://x.com/ms4nt1cz/status/2134064527125750196/video/1"
    files, post = downloader.download(url, tmp_path, "x", "1080")
    assert [f.name for f in files] == ["x_0.mp4"]
    assert post["author"] == "@ms4nt1cz" and post["text"] == "quando ela tá irritada"


def test_plano_b_cai_pro_vxtwitter(monkeypatch):
    import downloader

    def fake_json(url):
        if "fxtwitter" in url:
            raise OSError("fora do ar")
        return {"text": "oi", "user_screen_name": "b",
                "media_extended": [{"type": "video", "url": "https://v/b.mp4", "size": {"height": 720}}]}
    monkeypatch.setattr(downloader, "_http_json", fake_json)
    vids, meta = downloader._x_videos_from_apis("1")
    assert vids[0]["url"] == "https://v/b.mp4" and meta["author"] == "b"


def test_x_usa_api_antes_do_yt_dlp(monkeypatch, tmp_path):
    import downloader

    class NaoChama:
        def __init__(self, *a, **k):
            raise AssertionError("não devia chamar o yt-dlp")
    monkeypatch.setattr(downloader.yt_dlp, "YoutubeDL", NaoChama)
    monkeypatch.setattr(downloader, "_http_json", lambda u: {"tweet": {
        "text": "t", "author": {"screen_name": "a"}, "media": {"videos": [{"url": "https://v/x.mp4"}]}}})
    monkeypatch.setattr(downloader, "_http_download", lambda u, dest, cb=None: dest.write_bytes(b"1"))
    files, post = downloader.download("https://x.com/a/status/1", tmp_path, "x")
    assert files and post["author"] == "@a"


def test_tiktok_e_instagram():
    from downloader import find_links
    text = ("https://www.tiktok.com/@fulano/video/7312345678901234567?is_from_webapp=1 "
            "https://vm.tiktok.com/ZMabc123/ "
            "https://www.instagram.com/reel/C1a2b3c4d5/?igsh=xyz "
            "https://instagram.com/fulano/reels/ABCdef_12/ "
            "https://www.instagram.com/p/XyZ-123/")
    assert find_links(text) == [
        ("tt", "https://www.tiktok.com/@fulano/video/7312345678901234567"),
        ("tt", "https://vm.tiktok.com/ZMabc123"),
        ("ig", "https://www.instagram.com/reel/C1a2b3c4d5/"),
        ("ig", "https://www.instagram.com/reel/ABCdef_12/"),
        ("ig", "https://www.instagram.com/p/XyZ-123/"),
    ]


def test_info_tiktok():
    import downloader
    post = downloader._post_info({"description": "dancinha #fy", "uploader": "fulano"}, "tt", "u")
    assert post["author"] == "@fulano" and post["text"] == "dancinha #fy"
    assert "download" in downloader._video_format("tt", "1080")
