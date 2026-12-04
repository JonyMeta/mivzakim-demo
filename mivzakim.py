"""
Mivzakim traducidos al español -> Telegram.
Lee varios medios israelíes (RSS / sitemap), traduce lo nuevo con Gemini en UNA sola
llamada por corrida y lo manda a Telegram listo para pegar en WhatsApp.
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
# kind = "mivzak": se manda todo (salvo duplicados).
# kind = "nota":   feed de artículos; solo pasan noticias duras (ver FILTRAR_NOTAS).
# Para apagar una fuente, poné "on": False.
SOURCES = [
    # Kan: el sitio a veces responde 403 al programa; "quiet" = esos errores no avisan por Telegram.
    {"id": "kan", "name": "Kan", "on": True, "quiet": True, "kind": "mivzak", "type": "kan", "lang": "hebreo",
     "url": "https://www.kan.org.il/umbraco/surface/NewsFlashSurface/GetNews"
            "?timeZone=Asia%2FJerusalem&currentPageId=1579&isMobileApp=false"},
    {"id": "ynet", "name": "Ynet", "on": True, "kind": "mivzak", "type": "rss", "lang": "hebreo",
     "url": "https://www.ynet.co.il/Integration/StoryRss1854.xml"},
    {"id": "maariv", "name": "Maariv", "on": True, "kind": "mivzak", "type": "rss", "lang": "hebreo",
     "url": "https://www.maariv.co.il/Rss/RssFeedsMivzakiChadashot"},
    {"id": "toi", "name": "Times of Israel", "on": True, "kind": "mivzak", "type": "sitemap", "lang": "inglés",
     "url": "https://www.timesofisrael.com/news-sitemap.xml", "filter": "/liveblog_entry/"},
    {"id": "n12", "name": "N12", "on": True, "kind": "nota", "type": "rss", "lang": "hebreo",
     "url": "https://rcs.mako.co.il/rss/31750a2610f26110VgnVCM1000005201000aRCRD.xml"},
    {"id": "haaretz", "name": "Haaretz", "on": True, "kind": "nota", "type": "rss", "lang": "hebreo",
     "url": "https://www.haaretz.co.il/srv/htz---all-articles"},
    {"id": "israelhayom", "name": "Israel Hayom", "on": True, "kind": "nota", "type": "rss", "lang": "hebreo",
     "url": "https://www.israelhayom.co.il/rss.xml"},
    {"id": "jpost", "name": "Jerusalem Post", "on": True, "kind": "nota", "type": "rss", "lang": "inglés",
     "url": "https://www.jpost.com/rss/rssfeedsisraelnews.aspx"},
    {"id": "globes", "name": "Globes", "on": True, "kind": "nota", "type": "rss", "lang": "hebreo",
     "url": "https://www.globes.co.il/webservice/rss/rssfeeder.asmx/FeederNode?iID=2"},
    {"id": "calcalist", "name": "Calcalist", "on": True, "kind": "nota", "type": "rss", "lang": "hebreo",
     "url": "https://www.calcalist.co.il/Integration/StoryRss3674.xml"},
    # Medios palestinos y regionales (notas, pasan por el filtro)
    {"id": "sada", "name": "Sada News", "on": True, "kind": "nota", "type": "rss", "lang": "árabe",
     "url": "https://www.sadanews.ps/rss"},
    {"id": "wattan", "name": "Wattan", "on": True, "kind": "nota", "type": "rss", "lang": "árabe",
     "url": "https://www.wattan.net/rss"},
    {"id": "alquds", "name": "Al-Quds", "on": True, "kind": "nota", "type": "rss", "lang": "árabe",
     "url": "https://www.alquds.com/ar/rss"},
    {"id": "aljazeera", "name": "Al Jazeera", "on": True, "kind": "nota", "type": "rss", "lang": "árabe",
     "url": "https://www.aljazeera.net/aljazeerarss/a7c186be-1baa-4bd4-9d80-a84db769f779/73d0e1b4-532f-45ef-b135-bfdff8b8cab9"},
    {"id": "iranintl", "name": "Iran International", "on": True, "kind": "nota", "type": "rss", "lang": "inglés",
     "url": "https://www.iranintl.com/en/feed"},
    # Medios de EE.UU.: solo notas sobre Israel / Medio Oriente ("tema": filtro por palabras clave, ver MEDIO_ORIENTE)
    {"id": "nyt", "name": "New York Times", "on": True, "kind": "nota", "type": "rss", "lang": "inglés",
     "url": "https://rss.nytimes.com/services/xml/rss/nyt/MiddleEast.xml"},
    {"id": "axios", "name": "Axios", "on": True, "kind": "nota", "type": "rss", "lang": "inglés", "tema": True,
     "url": "https://api.axios.com/feed/"},
    {"id": "cnn", "name": "CNN", "on": True, "kind": "nota", "type": "sitemap", "lang": "inglés", "tema": True,
     "url": "https://www.cnn.com/sitemap/news.xml"},
    {"id": "wsj", "name": "Wall Street Journal", "on": True, "kind": "nota", "type": "sitemap", "lang": "inglés", "tema": True,
     "url": "https://www.wsj.com/wsjsitemaps/wsj_google_news.xml"},
    {"id": "wapo", "name": "Washington Post", "on": True, "kind": "nota", "type": "rss", "lang": "inglés", "tema": True,
     "url": "https://feeds.washingtonpost.com/rss/world"},
]

# Palabras clave para las fuentes con "tema": solo pasan notas que mencionen alguna (título, link o comienzo del texto).
MEDIO_ORIENTE = re.compile(
    r"israel|eisenkot|netanyahu|\bidf\b|jerusalem|tel.aviv|gaza|west.bank|hamas|hezbollah|lebanon|"
    r"syria|iran|tehran|houthi|yemen|saudi|qatar|egypt|jordan|iraq|persian.gulf|gulf.states|"
    r"hormuz|middle.?east|mideast|palestin",
    re.I)

ALERT_AFTER = 6           # avisar de un error recién cuando se repite 6 corridas seguidas (~30 min)
FILTRAR_NOTAS = True      # en fuentes "nota", descartar deportes, farándula, estilo de vida, opinión, etc.
STATE_FILE = Path(__file__).with_name("state.json")
GLOSSARY_FILE = Path(__file__).with_name("glosario.txt")
FIRST_RUN_SEND = 2        # cuando se agrega una fuente nueva, mandar solo sus últimos N
MAX_PER_RUN = 40          # tope de ítems que se traducen por corrida (el resto se saltea)
BATCH = 12                # ítems por llamada a Gemini (tandas chicas = respuestas más rápidas)
SEEN_KEEP = 3000          # cuántos IDs ya vistos recordar por fuente
PREFER_LITE = True        # Flash-Lite: 500 pedidos/día gratis (Flash común: solo 20)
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
    """Baja la fuente. Si falla, espera unos segundos y reintenta una vez (los cortes suelen ser de segundos)."""
    for attempt in (1, 2):
        try:
            r = requests.get(url, headers={"User-Agent": UA}, timeout=30)
            r.raise_for_status()
            return r.content
        except requests.RequestException:
            if attempt == 2:
                raise
            time.sleep(5)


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


def read_kan(src, raw):
    """Mivzakim de kan.org.il/newsflash: HTML con un bloque por día (hoy / ayer)."""
    text = raw.decode("utf-8", errors="replace")
    items = []
    for block in text.split('class="flashes-item"')[1:]:
        m = re.search(r"(\d{2})\.(\d{2})\.(\d{4})", block)
        if not m:
            continue
        day, month, year = (int(x) for x in m.groups())
        for chunk in block.split("f-news__item")[1:]:
            tm = re.search(r'class="time">\s*(\d{1,2}):(\d{2})', chunk)
            ttl = re.search(r'<div class="d-flex[^"]*">\s*<span>(.*?)</span>', chunk, re.S)
            if not tm or not ttl:
                continue
            title = clean(ttl.group(1))
            body_m = re.search(r'<div class="content">(.*?)(?:<a |</div>)', chunk, re.S)
            body = clean(body_m.group(1)) if body_m else ""
            link_m = re.search(r'<div class="content">.*?href="([^"]+)"', chunk, re.S)
            link = html.unescape(link_m.group(1)) if link_m else "https://www.kan.org.il/newsflash/"
            dt = datetime(year, month, day, int(tm.group(1)), int(tm.group(2)), tzinfo=TZ)
            items.append({"uid": f"{dt:%Y-%m-%d %H:%M} {title}", "title": title,
                          "body": body, "link": link, "dt": dt})
    return items


def read_source(src):
    raw = fetch(src["url"])
    readers = {"rss": read_rss, "sitemap": read_sitemap, "kan": read_kan}
    items = readers[src["type"]](src, raw)
    if src.get("tema"):
        # título + link + comienzo del texto (Axios trae la nota entera: una mención al pasar no alcanza)
        items = [i for i in items if MEDIO_ORIENTE.search(f'{i["title"]} {i["link"]} {i["body"][:300]}')]
    # más viejos primero, para mandarlos en orden
    items.sort(key=lambda i: i["dt"] or datetime.min.replace(tzinfo=timezone.utc))
    return items


# ---------------------------------------------------------------- traducción (Gemini)
_model_cache = None
_bad_models = set()   # modelos que fallaron en esta corrida (sin cupo, no existen, etc.)
_no_thinking_cfg = {}     # modelo -> niveles de "pensamiento" que rechazó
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
        lite = "lite" in n
        return ((lite if PREFER_LITE else not lite), ("preview" not in n), v, -len(n))

    names.sort(key=score, reverse=True)
    if _preferred in names:  # primero el que ya funcionó la vez anterior
        names.remove(_preferred)
        names.insert(0, _preferred)
    if not names:
        raise RuntimeError("No encontré un modelo Gemini Flash disponible.")
    _model_cache = names
    log("Modelos disponibles, en orden:", ", ".join(names[:6]))
    return _model_cache


def translate(items):
    """items: lista de dicts con src, title, body. Devuelve una lista paralela de dicts."""
    global _preferred
    glossary = GLOSSARY_FILE.read_text(encoding="utf-8") if GLOSSARY_FILE.exists() else ""
    payload = [{"i": n, "medio": it["src"]["name"], "idioma": it["src"]["lang"], "tipo": it["src"]["kind"],
                "titulo": it["title"], "texto": it["body"][:1200]} for n, it in enumerate(items)]
    filtro = (
        "- Para los de tipo \"nota\": \"publicar\" es true SOLO si es noticia dura de actualidad "
        "(política, seguridad, diplomacia, justicia y policía, economía relevante, emergencias, sociedad con "
        "impacto nacional). Es false para deportes, farándula, celebridades, televisión, gastronomía, turismo, "
        "consumo, estilo de vida, salud de divulgación, columnas de opinión, análisis y notas promocionales.\n"
        if FILTRAR_NOTAS else "- Para los de tipo \"nota\": \"publicar\" es true.\n")
    prompt = f"""Sos el editor de Kan en Español, el servicio en español de la radiodifusión pública de Israel.
Convertí estos ítems de medios israelíes (mivzakim y notas, en hebreo o inglés) en noticias breves en
español neutro de agencia. Para cada uno devolvé:
- "titulo": titular informativo, una sola frase, sin punto final.
- "cuerpo": 1 a 3 oraciones en formato de noticia (qué, quién, dónde, cuándo), sin repetir el titular
  palabra por palabra. Usá SOLO la información del original. Si el original no tiene más datos que
  el título, devolvé "cuerpo" vacío.
- "tweet": versión para X de hasta 250 caracteres (sin link, sin hashtags), autosuficiente.
- "publicar": true o false, según estas reglas:
- Para los de tipo "mivzak": "publicar" es true.
{filtro}- Si dos o más ítems cuentan el MISMO hecho, "publicar" es true solo en uno (preferí el de tipo
  "mivzak" o el más completo) y false en los demás.
Reglas de estilo:
- Estilo de cable: frases cortas, claras, sin adjetivos agregados, sin opinión.
- No inventes nada que no esté en el original. Si algo es ambiguo, traducilo literal.
- Atribuí las afirmaciones como en el original ("según la policía", "informó el Ejército").
- Respetá SIEMPRE el glosario.
- Devolvé SOLO JSON: una lista de objetos
  {{"i": n, "titulo": "...", "cuerpo": "...", "tweet": "...", "publicar": true}}
  con el mismo "i" que recibiste, uno por cada ítem.

GLOSARIO:
{glossary}

ÍTEMS:
{json.dumps(payload, ensure_ascii=False)}"""

    body = {
        "contents": [{"role": "user", "parts": [{"text": prompt}]}],
        "generationConfig": {"temperature": 0.2, "responseMimeType": "application/json"},
    }
    last_err = None
    tried = 0
    for model in candidate_models():
        if model in _bad_models or tried >= 5:
            continue
        tried += 1
        # Traducir no necesita "pensar": apagarlo hace la respuesta mucho más rápida.
        if model.startswith("gemini-2"):
            levels = [{"thinkingBudget": 0}]
        else:
            levels = [{"thinkingLevel": "minimal"}, {"thinkingLevel": "low"}]
        levels = [lv for lv in levels if json.dumps(lv) not in _no_thinking_cfg.get(model, set())] + [None]
        for attempt in range(5):
            t0 = time.time()
            req = json.loads(json.dumps(body))
            thinking = levels[0]
            if thinking:
                req["generationConfig"]["thinkingConfig"] = thinking
            try:
                r = requests.post(
                    f"https://generativelanguage.googleapis.com/v1beta/models/{model}:generateContent",
                    headers={"x-goog-api-key": GEMINI_KEY, "Content-Type": "application/json"},
                    json=req, timeout=120,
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
                log(f"  Traducido con {model} en {time.time() - t0:.0f}s ({len(items)} ítems)")
                _preferred = model
                if isinstance(out, dict):  # a veces lo envuelve: {"mivzakim": [...]}
                    out = next((v for v in out.values() if isinstance(v, list)), [])
                by_i = {o["i"]: o for o in out if isinstance(o, dict) and "i" in o}
                return [by_i.get(n, fallback(it)) for n, it in enumerate(items)]
            last_err = f"{model}: {r.status_code} {r.text[:300]}"
            log("  Gemini", last_err)
            if r.status_code == 400 and thinking:  # el modelo no acepta ese nivel: probar el siguiente
                _no_thinking_cfg.setdefault(model, set()).add(json.dumps(thinking))
                levels.pop(0)
                continue
            if r.status_code == 500 and attempt < 2:  # error pasajero: un reintento
                time.sleep(5)
                continue
            # 503 saturado, 429 sin cupo, 404 no existe, 403: pasar al modelo siguiente
            _bad_models.add(model)
            break
    raise RuntimeError(f"Gemini no respondió: {last_err}")


# ---------------------------------------------------------------- Telegram
def tg(method, **params):
    """Llama a Telegram. Reintenta hasta 3 veces si se corta la conexión, si pide esperar (429) o si falla su servidor."""
    for attempt in range(1, 4):
        try:
            r = requests.post(f"https://api.telegram.org/bot{TG_TOKEN}/{method}", json=params, timeout=30)
            data = r.json()
        except (requests.RequestException, ValueError) as ex:
            if attempt == 3:
                raise RuntimeError(f"Telegram {method}: sin conexión ({type(ex).__name__})")
            time.sleep(3 * attempt)
            continue
        if data.get("ok"):
            return data["result"]
        code = data.get("error_code")
        if attempt < 3 and (code == 429 or (code or 0) >= 500):
            time.sleep(min(int(data.get("parameters", {}).get("retry_after", 3 * attempt)), 30))
            continue
        raise RuntimeError(f"Telegram {method}: {data.get('description', data)}")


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
    return {"titulo": it["title"], "cuerpo": it["body"], "tweet": it["title"][:250],
            "publicar": it["src"]["kind"] == "mivzak"}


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
    errors = []
    candidates = []   # ítems nuevos de todas las fuentes
    mark_seen = {}    # src_id -> uids a marcar como vistos si todo sale bien
    for src in SOURCES:
        if not src.get("on", True):
            continue
        try:
            items = read_source(src)
        except Exception as ex:  # una fuente caída no frena a las demás
            if src.get("quiet"):  # fuente con cortes conocidos: solo queda en el log
                log(f"{src['name']}: no pude leer la fuente esta vez ({ex})")
            else:
                errors.append(f"{src['name']}: no pude leer la fuente ({ex})")
            continue
        seen = state.get(src["id"])
        first_run = seen is None
        seen = set(seen or [])
        new = [i for i in items if i["uid"] not in seen]
        log(f"{src['name']}: {len(items)} en la fuente, {len(new)} nuevos")
        picked = new[-FIRST_RUN_SEND:] if first_run else new
        for it in picked:
            it["src"] = src
        candidates += picked
        mark_seen[src["id"]] = [i["uid"] for i in new]

    epoch = datetime.min.replace(tzinfo=timezone.utc)
    candidates.sort(key=lambda i: i["dt"] or epoch)
    if len(candidates) > MAX_PER_RUN:
        log(f"Hay {len(candidates)} ítems nuevos; se traducen los {MAX_PER_RUN} más recientes.")
        candidates = candidates[-MAX_PER_RUN:]

    failed_uids = set()
    sent = skipped = send_fails = 0
    t_start = time.time()
    for start in range(0, len(candidates), BATCH):
        chunk = candidates[start:start + BATCH]
        if time.time() - t_start > 9 * 60:  # no pasarse del tiempo máximo de la corrida
            failed_uids |= {i["uid"] for i in chunk}
            continue
        try:
            translations = [fallback(i) for i in chunk] if DRY_RUN and not GEMINI_KEY else translate(chunk)
        except Exception as ex:
            errors.append(f"Traducción: falló ({ex})")
            failed_uids |= {i["uid"] for i in chunk}  # no se marcan como vistos: se reintentan
            continue
        for it, tr in zip(chunk, translations):
            if send_fails >= 3:  # Telegram caído: lo que queda se reintenta en la próxima corrida
                failed_uids.add(it["uid"])
                continue
            pub = tr.get("publicar", True)
            if pub is False or str(pub).strip().lower() in ("false", "no", "0"):
                skipped += 1
                continue
            try:
                send(format_message(it["src"], it, tr))
                sent += 1
                send_fails = 0
            except Exception as ex:  # no se marca como visto: se reintenta en la próxima corrida
                failed_uids.add(it["uid"])
                send_fails += 1
                log(f"No pude mandar a Telegram ({ex})")
                if send_fails == 3:
                    errors.append(f"Telegram: no pude mandar mensajes ({ex})")
    if candidates:
        log(f"Enviados: {sent} · Descartados por el filtro o duplicados: {skipped}"
            + (f" · Pendientes por error: {len(failed_uids)}" if failed_uids else ""))

    for sid, uids in mark_seen.items():
        state[sid] = list(state.get(sid, [])) + [u for u in uids if u not in failed_uids]

    # Avisar por Telegram solo si un error se repite ALERT_AFTER corridas seguidas (los cortes
    # de un rato no avisan), y avisar una vez cuando ese problema se arregla.
    racha = state.get("_racha", {})
    now = {e.split(" (")[0]: e for e in errors}
    nuevos_avisos = [now[k] for k in now if racha.get(k, 0) + 1 == ALERT_AFTER]
    arreglados = [k for k, n in racha.items() if k not in now and n >= ALERT_AFTER]
    state["_racha"] = {k: racha.get(k, 0) + 1 for k in now}
    state.pop("_errors", None)
    if _preferred:
        state["_model"] = _preferred
    save_state(state)
    for err in errors:
        log("ERROR:", err)
    if not DRY_RUN and TG_CHAT:
        try:
            if nuevos_avisos:
                tg("sendMessage", chat_id=TG_CHAT,
                   text=f"⚠️ Mivzakim (falla hace {ALERT_AFTER * 5} min): " + " | ".join(nuevos_avisos)[:3500])
            if arreglados:
                tg("sendMessage", chat_id=TG_CHAT, text="✅ Mivzakim: volvió a funcionar: " + ", ".join(k.split(":")[0] for k in arreglados))
        except Exception:
            pass


if __name__ == "__main__":
    main()
