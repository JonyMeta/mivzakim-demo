"""
Demo: mivzakim traducidos al español -> Telegram.
Fuentes de la demo: Ynet (RSS de mivzakim, hebreo) y Times of Israel (liveblog, inglés).
Corre en GitHub Actions cada ~10 minutos. Ver README.md.
"""

import html
import json
import os
import re
import sys
import time
import xml.etree.ElementTree as ET
from datetime import datetime, timezone
from email.utils import parsedate_to_datetime
from pathlib import Path
from urllib.parse import quote, urlencode
from zoneinfo import ZoneInfo

import feedparser
import requests

# ---------------------------------------------------------------- configuración
SOURCES = [
    {
        "id": "ynet",
        "name": "Ynet",
        "type": "rss",
        "url": "https://www.ynet.co.il/Integration/StoryRss1854.xml",
        "lang": "hebreo",
    },
    {
        "id": "toi",
        "name": "Times of Israel",
        "type": "sitemap",  # liveblog_entry del sitemap de noticias (solo títulos)
        "url": "https://www.timesofisrael.com/news-sitemap.xml",
        "filter": "/liveblog_entry/",
        "lang": "inglés",
    },
]

STATE_FILE = Path(__file__).with_name("state.json")
GLOSSARY_FILE = Path(__file__).with_name("glosario.txt")
FIRST_RUN_SEND = 3        # en la primera corrida, mandar solo los últimos N por fuente
MAX_PER_RUN = 15          # tope de mensajes por corrida (para no inundar)
SEEN_KEEP = 1500          # cuántos IDs ya vistos recordar
TZ = ZoneInfo("Asia/Jerusalem")
UA = "Mozilla/5.0 (compatible; KanEspanolDemo/1.0; +https://www.kan.org.il)"

TG_TOKEN = os.environ.get("TELEGRAM_BOT_TOKEN", "").strip()
TG_CHAT = os.environ.get("TELEGRAM_CHAT_ID", "").strip()
GEMINI_KEY = os.environ.get("GEMINI_API_KEY", "").strip()
GEMINI_MODEL = os.environ.get("GEMINI_MODEL", "").strip()   # opcional
DRY_RUN = os.environ.get("DRY_RUN") == "1"


def log(*a):
    print(*a, flush=True)


# ---------------------------------------------------------------- estado
def load_state():
    if STATE_FILE.exists():
        try:
            return json.loads(STATE_FILE.read_text(encoding="utf-8"))
        except json.JSONDecodeError:
            pass
    return {}


def save_state(state):
    for k, v in state.items():
        if isinstance(v, list):
            state[k] = v[-SEEN_KEEP:]
    STATE_FILE.write_text(json.dumps(state, ensure_ascii=False, indent=1), encoding="utf-8")


# ---------------------------------------------------------------- lectura de fuentes
def clean(text):
    text = re.sub(r"<[^>]+>", " ", text or "")
    text = html.unescape(text)
    return re.sub(r"\s+", " ", text).strip()


def parse_date(value):
    if not value:
        return None
    try:
        return parsedate_to_datetime(value)
    except (TypeError, ValueError):
        pass
    try:
        return datetime.fromisoformat(value.replace("Z", "+00:00"))
    except ValueError:
        return None


def fetch(url):
    r = requests.get(url, headers={"User-Agent": UA}, timeout=30)
    r.raise_for_status()
    return r.content


def read_rss(src, raw):
    feed = feedparser.parse(raw)
    items = []
    for e in feed.entries:
        link = e.get("link", "")
        uid = e.get("id") or link or e.get("title", "")
        title = clean(e.get("title", ""))
        body = clean(e.get("summary", ""))
        if body == title:
            body = ""
        dt = parse_date(e.get("published") or e.get("updated"))
        items.append({"uid": uid, "title": title, "body": body, "link": link, "dt": dt})
    return items


def read_sitemap(src, raw):
    ns = {
        "s": "http://www.sitemaps.org/schemas/sitemap/0.9",
        "n": "http://www.google.com/schemas/sitemap-news/0.9",
    }
    root = ET.fromstring(raw)
    items = []
    for u in root.findall("s:url", ns):
        loc = (u.findtext("s:loc", default="", namespaces=ns) or "").strip()
        if src.get("filter") and src["filter"] not in loc:
            continue
        title = clean(u.findtext("n:news/n:title", default="", namespaces=ns))
        if not title:  # sin título: lo armamos desde el link
            title = loc.rstrip("/").split("/")[-1].replace("-", " ").capitalize()
        dt = parse_date(u.findtext("n:news/n:publication_date", default="", namespaces=ns))
        items.append({"uid": loc, "title": title, "body": "", "link": loc, "dt": dt})
    return items


def read_source(src):
    raw = fetch(src["url"])
    items = read_rss(src, raw) if src["type"] == "rss" else read_sitemap(src, raw)
    # más viejos primero, para mandarlos en orden
    items.sort(key=lambda i: i["dt"] or datetime.min.replace(tzinfo=timezone.utc))
    return items


# ---------------------------------------------------------------- traducción (Gemini)
_model_cache = None
_bad_models = set()   # modelos que fallaron en esta corrida (sin cupo, no existen, etc.)
_no_thinking_cfg = set()  # modelos que rechazan el ajuste de "pensamiento"
_preferred = None     # el último modelo que funcionó (se guarda en state.json)


def candidate_models():
    """Lista de modelos Flash disponibles en la cuenta, del preferido al último recurso."""
    global _model_cache
    if GEMINI_MODEL:
        return [GEMINI_MODEL]
    if _model_cache:
        return _model_cache
    r = requests.get(
        "https://generativelanguage.googleapis.com/v1beta/models",
        headers={"x-goog-api-key": GEMINI_KEY}, params={"pageSize": 200}, timeout=30,
    )
    r.raise_for_status()
    names = []
    for m in r.json().get("models", []):
        name = m["name"].split("/")[-1]
        if "generateContent" not in m.get("supportedGenerationMethods", []):
            continue
        if "flash" not in name or any(x in name for x in ("image", "tts", "audio", "live", "thinking", "exp")):
            continue
        names.append(name)

    def score(n):
        ver = re.findall(r"gemini-(\d+(?:\.\d+)?)", n)
        v = float(ver[0]) if ver else 0
        return (("preview" not in n), ("lite" not in n), v, -len(n))

    names.sort(key=score, reverse=True)
    if _preferred in names:  # primero el que ya funcionó la vez anterior
        names.remove(_preferred)
        names.insert(0, _preferred)
    if not names:
        raise RuntimeError("No encontré un modelo Gemini Flash disponible.")
    _model_cache = names
    log("Modelos disponibles, en orden:", ", ".join(names[:6]))
    return _model_cache


def translate(items, lang):
    global _preferred
    glossary = GLOSSARY_FILE.read_text(encoding="utf-8") if GLOSSARY_FILE.exists() else ""
    payload = [{"i": n, "titulo": it["title"], "texto": it["body"]} for n, it in enumerate(items)]
    prompt = f"""Sos el editor de Kan en Español, el servicio en español de la radiodifusión pública de Israel.
Convertí estos mivzakim (flashes de noticias, en {lang}) en noticias breves en español neutro de agencia.
Para cada uno devolvé:
- "titulo": titular informativo, una sola frase, sin punto final.
- "cuerpo": 1 a 3 oraciones en formato de noticia (qué, quién, dónde, cuándo), sin repetir el titular
  palabra por palabra. Usá SOLO la información del original. Si el original no tiene más datos que
  el título, devolvé "cuerpo" vacío.
- "tweet": versión para X de hasta 250 caracteres (sin link, sin hashtags), autosuficiente.
Reglas:
- Estilo de cable: frases cortas, claras, sin adjetivos agregados, sin opinión.
- No inventes nada que no esté en el original. Si algo es ambiguo, traducilo literal.
- Atribuí las afirmaciones como en el original ("según la policía", "informó el Ejército").
- Respetá SIEMPRE el glosario.
- Devolvé SOLO JSON: una lista de objetos {{"i": n, "titulo": "...", "cuerpo": "...", "tweet": "..."}}
  con el mismo "i" que recibiste.

GLOSARIO:
{glossary}

MIVZAKIM:
{json.dumps(payload, ensure_ascii=False)}"""

    body = {
        "contents": [{"role": "user", "parts": [{"text": prompt}]}],
        "generationConfig": {"temperature": 0.2, "responseMimeType": "application/json"},
    }
    last_err = None
    tried = 0
    for model in candidate_models():
        if model in _bad_models or tried >= 4:
            continue
        tried += 1
        # Traducir no necesita "pensar": apagarlo hace la respuesta mucho más rápida.
        thinking = {"thinkingBudget": 0} if model.startswith("gemini-2") else {"thinkingLevel": "minimal"}
        use_thinking_cfg = model not in _no_thinking_cfg
        for attempt in range(3):
            t0 = time.time()
            req = json.loads(json.dumps(body))
            if use_thinking_cfg:
                req["generationConfig"]["thinkingConfig"] = thinking
            try:
                r = requests.post(
                    f"https://generativelanguage.googleapis.com/v1beta/models/{model}:generateContent",
                    headers={"x-goog-api-key": GEMINI_KEY, "Content-Type": "application/json"},
                    json=req, timeout=90,
                )
            except requests.RequestException as ex:
                last_err = f"{model}: {ex}"
                log("  Gemini", last_err)
                _bad_models.add(model)
                break
            if r.status_code == 200:
                try:
                    text = r.json()["candidates"][0]["content"]["parts"][0]["text"]
                    out = json.loads(text)
                except (KeyError, IndexError, ValueError) as ex:
                    last_err = f"{model}: respuesta inválida ({ex})"
                    log("  Gemini", last_err)
                    break
                log(f"  Traducido con {model} en {time.time() - t0:.0f}s")
                _preferred = model
                if isinstance(out, dict):  # a veces lo envuelve: {"mivzakim": [...]}
                    out = next((v for v in out.values() if isinstance(v, list)), [])
                by_i = {o["i"]: o for o in out if isinstance(o, dict) and "i" in o}
                return [by_i.get(n, fallback(it)) for n, it in enumerate(items)]
            last_err = f"{model}: {r.status_code} {r.text[:300]}"
            log("  Gemini", last_err)
            if r.status_code == 400 and use_thinking_cfg:  # el modelo no acepta ese ajuste
                _no_thinking_cfg.add(model)
                use_thinking_cfg = False
                continue
            if r.status_code in (500, 503) and attempt == 0:
                time.sleep(5)
                continue
            _bad_models.add(model)  # 429 sin cupo, 404 no existe, 400/403: probar el siguiente
            break
    raise RuntimeError(f"Gemini no respondió: {last_err}")


# ---------------------------------------------------------------- Telegram
def tg(method, **params):
    r = requests.post(f"https://api.telegram.org/bot{TG_TOKEN}/{method}", json=params, timeout=30)
    data = r.json()
    if not data.get("ok"):
        raise RuntimeError(f"Telegram {method}: {data}")
    return data["result"]


def show_chat_ids():
    log("Falta TELEGRAM_CHAT_ID. Chats que le escribieron al bot recientemente:")
    seen = set()
    for u in tg("getUpdates"):
        msg = u.get("message") or u.get("channel_post") or u.get("my_chat_member") or {}
        chat = msg.get("chat")
        if chat and chat["id"] not in seen:
            seen.add(chat["id"])
            label = chat.get("title") or chat.get("username") or chat.get("first_name")
            log(f"  TELEGRAM_CHAT_ID = {chat['id']}   ({chat.get('type')}: {label})")
    if not seen:
        log("  Ninguno. Mandale /start al bot (o agregalo al grupo y escribí algo) y volvé a correr.")


def fallback(it):
    """Si no hay traducción, al menos el original (para no perder el mivzak)."""
    return {"titulo": it["title"], "cuerpo": it["body"], "tweet": it["title"][:250]}


def format_message(src, it, tr):
    """Texto listo para pegar en WhatsApp: *titular* (negrita de WhatsApp), cuerpo y link."""
    titulo = (tr.get("titulo") or "").strip().rstrip(".")
    cuerpo = (tr.get("cuerpo") or tr.get("texto") or "").strip()
    parts = [f"*{titulo}*"]
    if cuerpo:
        parts.append(cuerpo)
    if it["link"]:
        parts += ["", it["link"]]
    text = "\n".join(parts)

    tweet = (tr.get("tweet") or titulo).strip()
    if len(tweet) > 250:
        tweet = tweet[:249].rsplit(" ", 1)[0] + "…"
    x_params = {"text": tweet}
    if it["link"]:
        x_params["url"] = it["link"]  # X cuenta cualquier link como 23 caracteres
    x_url = "https://x.com/intent/post?" + urlencode(x_params, quote_via=quote)
    return text, {"inline_keyboard": [[{"text": "Publicar en X", "url": x_url}]]}


def send(message):
    text, buttons = message
    if DRY_RUN:
        log("----- (DRY_RUN) mensaje -----\n" + text + "\n[botón X] " + buttons["inline_keyboard"][0][0]["url"])
        return
    # sin parse_mode: los *asteriscos* quedan literales y se copian tal cual a WhatsApp
    tg("sendMessage", chat_id=TG_CHAT, text=text, reply_markup=buttons,
       link_preview_options={"is_disabled": True})
    time.sleep(1.2)  # Telegram: no más de ~1 mensaje/seg al mismo chat


# ---------------------------------------------------------------- main
def main():
    if not DRY_RUN:
        missing = [n for n, v in [("TELEGRAM_BOT_TOKEN", TG_TOKEN), ("GEMINI_API_KEY", GEMINI_KEY)] if not v]
        if missing:
            sys.exit("Faltan secretos: " + ", ".join(missing))
        if not TG_CHAT:
            show_chat_ids()
            return

    global _preferred
    state = load_state()
    _preferred = state.get("_model")
    budget = MAX_PER_RUN
    errors = []

    for src in SOURCES:
        try:
            items = read_source(src)
        except Exception as ex:  # una fuente caída no frena a la otra
            errors.append(f"{src['name']}: no pude leer la fuente ({ex})")
            continue

        seen = state.get(src["id"])
        first_run = seen is None
        seen = set(seen or [])
        new = [i for i in items if i["uid"] not in seen]
        log(f"{src['name']}: {len(items)} en la fuente, {len(new)} nuevos")

        to_send = new[-FIRST_RUN_SEND:] if first_run else new[-budget:]
        skipped = [i for i in new if i not in to_send]

        if to_send and budget > 0:
            try:
                translations = [] if DRY_RUN and not GEMINI_KEY else translate(to_send, src["lang"])
            except Exception as ex:
                errors.append(f"{src['name']}: falló la traducción ({ex})")
                continue  # no marcar como vistos: se reintenta en la próxima corrida
            for it, tr in zip(to_send, translations or [fallback(i) for i in to_send]):
                send(format_message(src, it, tr))
                budget -= 1

        state[src["id"]] = list(state.get(src["id"], [])) + [i["uid"] for i in to_send + skipped]

    # avisar por Telegram solo cuando cambia el tipo de error (no cada 10 minutos)
    error_kinds = sorted(e.split(" (")[0] for e in errors)
    notify = error_kinds and error_kinds != state.get("_errors", [])
    state["_errors"] = error_kinds
    if _preferred:
        state["_model"] = _preferred
    save_state(state)
    for err in errors:
        log("ERROR:", err)
    if notify and not DRY_RUN and TG_CHAT:
        try:
            tg("sendMessage", chat_id=TG_CHAT, text="⚠️ Mivzakim: " + " | ".join(errors)[:3500])
        except Exception:
            pass


if __name__ == "__main__":
    main()
