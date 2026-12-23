"""Envío de avisos por Telegram y correo (solo biblioteca estándar)."""
import http.client
import json
import smtplib
import time
import urllib.error
import urllib.parse
import urllib.request
from email.message import EmailMessage

from . import ajustes


MAX_TELEGRAM = 4000        # Telegram rechaza los mensajes de más de 4096 caracteres


def trocea(texto, n=MAX_TELEGRAM):
    """Parte un texto largo en mensajes de hasta n caracteres, cortando entre párrafos (un producto por párrafo)."""
    trozos, actual = [], ""
    for p in texto.split("\n\n"):
        while len(p) > n:                      # un párrafo que no cabe ni solo
            if actual:
                trozos.append(actual)
                actual = ""
            trozos.append(p[:n])
            p = p[n:]
        if actual and len(actual) + 2 + len(p) > n:
            trozos.append(actual)
            actual = p
        else:
            actual = f"{actual}\n\n{p}" if actual else p
    return trozos + [actual] if actual else trozos


def telegram(texto, a=None):
    a = a or ajustes.carga()
    if not (a["telegram_token"] and a["telegram_chat"]):
        raise ValueError("falta el token o el chat de Telegram")
    url = f"https://api.telegram.org/bot{a['telegram_token']}/sendMessage"
    queda = 120                 # segundos que se puede esperar en todo el mensaje (la revisión no se para más)
    for i, trozo in enumerate(trocea(texto)):
        datos = urllib.parse.urlencode({"chat_id": a["telegram_chat"], "text": trozo,
                                        "disable_web_page_preview": "true"}).encode()
        # Si ya salió algún trozo, el que falla se reintenta: si no, la siguiente revisión reenviaba el mensaje entero
        for intento in range(3 if i else 1):
            ultimo = intento == (2 if i else 0)
            try:
                with urllib.request.urlopen(urllib.request.Request(url, data=datos), timeout=20) as r:
                    respuesta = json.load(r)
            except urllib.error.HTTPError as e:
                if (e.code != 429 and e.code < 500) or ultimo:
                    raise                  # 400, 401, 403…: repetirlo da lo mismo
                espera = 3
                if e.code == 429:          # «demasiados mensajes»: Telegram dice cuánto esperar
                    try:
                        espera = int((json.loads(e.read() or b"{}").get("parameters") or {}).get("retry_after") or 3)
                    except Exception:      # noqa: BLE001  (si no se entiende, lo de siempre)
                        espera = 3
                    # Sin nada enviado aún, no se para la revisión: queda para la siguiente. Con parte ya enviada, se espera
                    # (hasta 2 min): si no, la siguiente revisión mandaría otra vez lo que ya llegó
                    if espera > (queda if i else min(30, queda)):
                        raise
                    espera = max(espera, 1)
                queda -= espera
                time.sleep(espera)
                continue
            except (OSError, ValueError, http.client.HTTPException):    # sin red, respuesta cortada o ilegible: pasajero
                if ultimo or queda < 3:
                    raise
                queda -= 3
                time.sleep(3)
                continue
            if not respuesta.get("ok"):
                raise RuntimeError("Telegram rechazó el mensaje")
            break


def detectar_chat(a=None):
    """Lee el último mensaje enviado al bot y devuelve su chat_id."""
    a = a or ajustes.carga()
    if not a["telegram_token"]:
        raise ValueError("falta el token de Telegram")
    from . import telegram_bot           # si el bot de órdenes está escuchando, es él quien recibe los mensajes
    if telegram_bot.ultimo_chat:
        return telegram_bot.ultimo_chat
    url =f"https://api.telegram.org/bot{a['telegram_token']}/getUpdates"
    with urllib.request.urlopen(url, timeout=20) as r:
        res = json.load(r).get("result", [])
    for u in reversed(res):
        m = u.get("message") or u.get("channel_post")
        if m:
            return str(m["chat"]["id"])
    raise ValueError("no hay mensajes: escribe algo a tu bot en Telegram y reintenta")


def correo(asunto, texto, a=None):
    a = a or ajustes.carga()
    if not (a["smtp_servidor"] and a["correo_destino"]):
        raise ValueError("falta el servidor SMTP o el correo de destino")
    m = EmailMessage()
    m["Subject"], m["From"], m["To"] = asunto, a["smtp_usuario"] or a["correo_destino"], a["correo_destino"]
    m.set_content(texto)
    puerto = int(a["smtp_puerto"])
    if puerto == 465:
        s = smtplib.SMTP_SSL(a["smtp_servidor"], puerto, timeout=25)
    else:
        s = smtplib.SMTP(a["smtp_servidor"], puerto, timeout=25)
        s.starttls()
    with s:
        if a["smtp_usuario"]:
            s.login(a["smtp_usuario"], a["smtp_clave"])
        s.send_message(m)


def envia(canales, asunto, texto):
    """Envía por los canales pedidos ('telegram', 'correo'). Devuelve {canal: error|None}."""
    informe = {}
    for c in canales:
        try:
            if c == "telegram":
                telegram(f"{asunto}\n\n{texto}")
            elif c == "correo":
                correo(asunto, texto)
            else:
                continue
            informe[c] = None
        except Exception as e:
            informe[c] = str(e)[:120]
    return informe
