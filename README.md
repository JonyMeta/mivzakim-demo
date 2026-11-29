# Demo: mivzakim traducidos → Telegram

Lee los mivzakim de **Ynet** (hebreo) y el liveblog de **Times of Israel** (inglés) cada ~10 minutos,
los traduce al español con Gemini usando `glosario.txt`, y los manda a un chat de Telegram.
Cada mensaje dice "DEMO · fuente: …" y trae el original plegado y el link.

Es una demo de la herramienta. Para uso real, la fuente se reemplaza por el feed de mivzakim de Kan
(cambiar `SOURCES` en `mivzakim.py`).

## Archivos
- `mivzakim.py`: el programa.
- `glosario.txt`: cómo traducir siglas y nombres. Editable desde GitHub (ícono del lápiz).
- `requirements.txt`: librerías.
- `.github/workflows/mivzakim.yml`: el reloj que lo corre cada 10 minutos.
- `state.json`: se crea solo; recuerda qué mivzakim ya se mandaron. No tocar.

## Secretos (Settings → Secrets and variables → Actions)
- `TELEGRAM_BOT_TOKEN`: el token que da @BotFather.
- `GEMINI_API_KEY`: la clave de Google AI Studio.
- `TELEGRAM_CHAT_ID`: a qué chat mandar. Si falta, el programa lista los chats que le escribieron al bot.

## Pausar / reanudar
Actions → "Mivzakim demo" → botón "…" → Disable workflow (o Enable workflow).
