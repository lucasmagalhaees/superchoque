import time

import feedui
import podcast


def test_paginacao_e_botoes(data_dir):
    podcast._state = {"tokens": {}, "episodes": {"7": []}, "settings": {}, "user_settings": {}}
    for i in range(10):
        podcast._state["episodes"]["7"].append(
            {"id": f"e{i}", "title": f"Ep {i}", "file": "x", "mime": "audio/mpeg", "size": 1,
             "ts": time.time(), "opt": True, "pinned": i == 0})
    text, kb = feedui.feed_page(7, 0)
    labels = [r[0].text for r in kb.inline_keyboard]
    assert labels[0].endswith("Ep 9")  # mais novo primeiro
    assert len(kb.inline_keyboard) == feedui.PAGE_SIZE + 3  # + navegação + assistir + meus feeds
    _, kb2 = feedui.feed_page(7, 1)
    assert any("📌" in r[0].text for r in kb2.inline_keyboard)
