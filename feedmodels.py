"""🧊 Modelos de feed: o admin congela o feed dele com um nome; outros usuários pedem pra clonar.

- /congelar Nome  → tira uma "foto" do feed do admin (os arquivos são hardlinks: não ocupa espaço a mais
  e apagar o episódio original não estraga o modelo).
- /clonar         → a pessoa escolhe um modelo e pede; o admin aprova com ✅ e os episódios entram no
  feed dela (fixados, pra não sumirem pelo prazo).
"""
import logging
import os
import shutil
import time
import uuid

from telegram import InlineKeyboardButton, InlineKeyboardMarkup, Update
from telegram.ext import ContextTypes

import podcast
from config import ADMIN_ID
from users import _names, can, is_allowed

log = logging.getLogger("x-video-bot.feedmodels")

TPL_DIR = podcast.MEDIA_DIR / "_modelos"


def _btn(text: str, data: str) -> InlineKeyboardButton:
    return InlineKeyboardButton(text, callback_data=data)


def _models() -> dict:
    return podcast._state.setdefault("templates", {})


def _link(src, dst) -> None:
    dst.parent.mkdir(parents=True, exist_ok=True)
    try:
        os.link(src, dst)
    except OSError:
        shutil.copy2(src, dst)


def models() -> list[tuple[str, dict]]:
    """Padrão primeiro, depois o mais novo."""
    return sorted(_models().items(), key=lambda kv: (not kv[1].get("default"), -kv[1].get("created", 0)))


def get(tid: str) -> dict | None:
    return _models().get(tid)


def describe(m: dict) -> str:
    hours = sum(e.get("duration", 0) for e in m["eps"]) / 3600
    return f"{m['name']} ({len(m['eps'])} ep · {hours:.1f} h)"


def freeze(name: str, src_uid: int = ADMIN_ID) -> str:
    """Congela o feed de src_uid como modelo. Devolve o id."""
    tid = uuid.uuid4().hex[:8]
    eps = []
    for ep in sorted(podcast._state["episodes"].get(str(src_uid), []), key=lambda e: e["ts"]):
        src = podcast.MEDIA_DIR / str(src_uid) / ep["file"]
        if not src.exists():
            continue
        _link(src, TPL_DIR / tid / ep["file"])
        tr = podcast.transcript_path(src_uid, ep["id"])
        if tr.exists():
            _link(tr, TPL_DIR / tid / f"{ep['id']}.txt")
        eps.append({k: v for k, v in ep.items() if k not in ("pinned",)})
    _models()[tid] = {"name": name.strip()[:60], "created": time.time(), "eps": eps,
                      "default": not _models()}  # o 1º vira padrão
    podcast._save()
    return tid


def delete(tid: str) -> bool:
    if _models().pop(tid, None) is None:
        return False
    shutil.rmtree(TPL_DIR / tid, ignore_errors=True)
    podcast._save()
    return True


def set_default(tid: str) -> None:
    for k, m in _models().items():
        m["default"] = k == tid
    podcast._save()


def clone(tid: str, uid: int) -> tuple[int, int]:
    """Copia os episódios do modelo pro feed de uid. Devolve (adicionados, já tinha)."""
    m = get(tid)
    if not m:
        raise LookupError("modelo não existe")
    key = str(uid)
    eps = podcast._state["episodes"].setdefault(key, [])
    have = {e.get("sha") for e in eps if e.get("sha")}
    added = skipped = 0
    base = time.time()
    for i, ep in enumerate(m["eps"]):
        if ep.get("sha") and ep["sha"] in have:
            skipped += 1
            continue
        src = TPL_DIR / tid / ep["file"]
        if not src.exists():
            continue
        new_id = uuid.uuid4().hex[:12]
        ext = ep["file"].rsplit(".", 1)[-1]
        dest = podcast.MEDIA_DIR / key / f"{new_id}.{ext}"
        _link(src, dest)
        tr = TPL_DIR / tid / f"{ep['id']}.txt"
        if tr.exists():
            _link(tr, podcast.transcript_path(uid, new_id))
        eps.append(ep | {"id": new_id, "file": dest.name, "ts": base + i, "pinned": True,
                         "from_model": tid})
        added += 1
    podcast.prune(uid)
    podcast._save()
    return added, skipped


# ---------------------------------------------------------------- telas e comandos

def picker() -> tuple[str, InlineKeyboardMarkup] | None:
    ms = models()
    if not ms:
        return None
    rows = [[_btn(("⭐ " if m.get("default") else "📚 ") + describe(m), f"mq:{tid}")] for tid, m in ms]
    return ("📚 Feeds prontos\n\nEscolhe um pra clonar. Os episódios entram no seu feed (fixados) "
            "depois que o admin aprovar."), InlineKeyboardMarkup(rows)


async def cmd_clone(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    page = picker()
    if not page:
        await update.message.reply_text("Ainda não tem nenhum feed pronto pra clonar.")
        return
    await update.message.reply_text(page[0], reply_markup=page[1])


async def cmd_freeze(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    if update.effective_user.id != ADMIN_ID:
        return
    name = " ".join(context.args or []).strip()
    if not name:
        await update.message.reply_text("🧊 Usa assim: /congelar Nome do modelo\n"
                                        "Tira uma foto do seu feed agora; quem pedir /clonar recebe esses episódios.")
        return
    if not podcast._state["episodes"].get(str(ADMIN_ID)):
        await update.message.reply_text("Seu feed tá vazio, não tem o que congelar.")
        return
    tid = freeze(name)
    m = get(tid)
    await update.message.reply_text(
        f"🧊 Congelado: {describe(m)}{' · ⭐ padrão' if m['default'] else ''}\n"
        "Gerenciar: /admin → 🎧 Feeds → 🧊 Modelos. Usuários pedem com /clonar.")


async def on_user_button(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    """mql = abre a lista; mq:<tid> = pede a clonagem."""
    q = update.callback_query
    uid = update.effective_user.id
    if q.data == "mql":
        page = picker()
        await q.answer()
        if page:
            await q.message.reply_text(page[0], reply_markup=page[1])
        return
    tid = q.data.split(":", 1)[1]
    m = get(tid)
    if not m:
        await q.answer("Esse modelo não existe mais.", show_alert=True)
        return
    if uid == ADMIN_ID:  # o admin não precisa pedir pra si mesmo
        added, skipped = clone(tid, uid)
        await q.answer(f"✅ {added} episódio(s) no seu feed" + (f" ({skipped} já tinha)" if skipped else ""),
                       show_alert=True)
        return
    name = _names().get(uid, str(uid))
    await context.bot.send_message(
        ADMIN_ID, f"📥 {name} quer clonar o feed “{describe(m)}”.",
        reply_markup=InlineKeyboardMarkup([[_btn("✅ Aprovar", f"mca:{uid}:{tid}"),
                                            _btn("❌ Recusar", f"mcr:{uid}:{tid}")]]))
    await q.answer("📨 Pedido enviado pro admin!")
    try:
        await q.edit_message_text(f"📨 Pedido de clonagem de “{m['name']}” enviado. Te aviso quando o admin aprovar.")
    except Exception:
        pass


async def on_admin_button(q, context, data: str) -> None:
    """mca/mcr = aprovar/recusar pedido; mt = lista de modelos; mto/mtd/mtx = abrir/padrão/apagar."""
    kind, *rest = data.split(":")
    if kind in ("mca", "mcr"):
        uid, tid = int(rest[0]), rest[1]
        m = get(tid)
        if kind == "mcr" or not m:
            await q.answer("Recusado." if kind == "mcr" else "Esse modelo não existe mais.")
            await q.edit_message_text((q.message.text or "") + "\n\n❌ Recusado.")
            try:
                await context.bot.send_message(uid, f"❌ O admin recusou a clonagem de “{m['name'] if m else 'feed'}”.")
            except Exception:
                pass
            return
        if not (is_allowed(uid) and can(uid, "audio")):
            await q.answer("Essa pessoa não tem mais permissão de podcast.", show_alert=True)
            return
        added, skipped = clone(tid, uid)
        await q.answer(f"✅ Clonado: {added} episódio(s)")
        await q.edit_message_text((q.message.text or "") + f"\n\n✅ Aprovado: {added} episódio(s) clonado(s)"
                                  + (f", {skipped} já tinha." if skipped else "."))
        try:
            await context.bot.send_message(
                uid, f"✅ “{m['name']}” chegou no seu feed: {added} episódio(s) (fixados)"
                     + (f", {skipped} você já tinha" if skipped else "") + f".\n\n🎧 {podcast.feed_url(uid)}",
                disable_web_page_preview=True)
        except Exception:
            log.warning("não consegui avisar %s da clonagem", uid)
        return

    from admin import _show
    if kind == "mtd":
        set_default(rest[0])
        await q.answer("⭐ Agora é o padrão")
    elif kind == "mtx":
        delete(rest[0])
        await q.answer("🗑️ Modelo apagado (os feeds que já clonaram continuam com os episódios)")
        kind = "mt"
    else:
        await q.answer()
    if kind == "mt":
        await _show(q, models_page(), edit=True)
    else:
        await _show(q, model_page(rest[0]), edit=True)


def models_page() -> tuple[str, InlineKeyboardMarkup]:
    rows = [[_btn(("⭐ " if m.get("default") else "🧊 ") + describe(m), f"mto:{tid}")] for tid, m in models()]
    rows.append([_btn("⬅️ Feeds", "fl")])
    text = "🧊 Modelos de feed\n\n"
    text += ("Toca num pra tornar padrão ou apagar." if len(rows) > 1 else "Nenhum ainda.")
    text += "\n\nPra criar: /congelar Nome (congela o seu feed do jeito que está agora)."
    return text, InlineKeyboardMarkup(rows)


def model_page(tid: str) -> tuple[str, InlineKeyboardMarkup]:
    m = get(tid)
    if not m:
        return models_page()
    clones = sum(1 for eps in podcast._state["episodes"].values() if any(e.get("from_model") == tid for e in eps))
    titles = "\n".join(f"  • {e['title'][:60]}" for e in m["eps"][:15])
    more = f"\n  … +{len(m['eps']) - 15}" if len(m["eps"]) > 15 else ""
    rows = []
    if not m.get("default"):
        rows.append([_btn("⭐ Tornar padrão", f"mtd:{tid}")])
    rows.append([_btn("🗑️ Apagar modelo", f"mtx:{tid}")])
    rows.append([_btn("⬅️ Modelos", "mt")])
    return (f"🧊 {describe(m)}{' · ⭐ padrão' if m.get('default') else ''}\n"
            f"👥 Clonado por {clones} pessoa(s)\n\n{titles}{more}"), InlineKeyboardMarkup(rows)
