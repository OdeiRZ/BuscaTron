"""Envío de avisos por Telegram y correo (solo biblioteca estándar)."""
import http.client
import json
import smtplib
import ssl
import time
import urllib.error
import urllib.parse
import urllib.request
from email.message import EmailMessage

from . import ajustes


class FaltaAjuste(ValueError):
    """Falta algo en Ajustes (token, chat, servidor de correo): insistir no lo arregla."""


LIMITE_TELEGRAM = 120     # segundos para los reintentos de un mensaje: pasado esto no se espera ni se reintenta más (un envío
                          # ya empezado puede tardar más: el tiempo límite de urllib es por cada espera de la conexión)
CANALES = ("telegram", "correo")       # por dónde se puede avisar, además de la pestaña Avisos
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


def _envia_trozo(url, datos, queda):
    """Un envío a Telegram. El tiempo límite de urllib es por cada espera de la conexión (no por el envío entero), así que
    un envío lento puede pasar de LIMITE_TELEGRAM. Se deja así a propósito: cortar un envío en marcha no lo para (puede
    llegar igual). Si Telegram acepta el mensaje pero tarda más de 20 s en contestar, se toma como fallo y puede llegar
    repetido: es raro y es mejor que perder el aviso."""
    with urllib.request.urlopen(urllib.request.Request(url, data=datos), timeout=min(20, queda)) as r:
        return json.load(r)


def telegram(texto, a=None):
    a = a or ajustes.carga()
    if not (a["telegram_token"] and a["telegram_chat"]):
        raise FaltaAjuste("falta el token o el chat de Telegram")
    url = f"https://api.telegram.org/bot{a['telegram_token']}/sendMessage"
    fin = time.monotonic() + LIMITE_TELEGRAM     # todo el mensaje, esperas y envíos (ver _envia_trozo)
    for i, trozo in enumerate(trocea(texto)):
        datos = urllib.parse.urlencode({"chat_id": a["telegram_chat"], "text": trozo,
                                        "disable_web_page_preview": "true"}).encode()
        # El primer trozo no se reintenta (si falla, nada ha salido: la siguiente revisión lo vuelve a intentar entero). Los
        # demás sí, porque lo anterior ya llegó y reenviarlo todo repetiría lo que ya tienes; y si aun así fallan, el mensaje
        # cuenta como enviado (te llegó el principio; lo demás está en la pestaña Avisos).
        try:
            _manda_trozo(url, datos, i, fin)
        except Exception as e:           # noqa: BLE001
            if not i:
                raise
            print(f"Telegram: el trozo {i + 1} no llegó ({str(e)[:80]}); el principio del mensaje sí", flush=True)
            return


def _manda_trozo(url, datos, i, fin):
    """Un trozo del mensaje, con sus reintentos (ver telegram)."""
    for intento in range(3 if i else 1):
        ultimo = intento == (2 if i else 0)
        queda = fin - time.monotonic()
        if queda <= 1:
            raise TimeoutError("Telegram no responde a tiempo")
        try:
            respuesta = _envia_trozo(url, datos, queda)
        except urllib.error.HTTPError as e:
            if (e.code != 429 and e.code < 500) or ultimo:
                raise                  # 400, 401, 403…: repetirlo da lo mismo
            espera = 3
            if e.code == 429:          # «demasiados mensajes»: Telegram dice cuánto esperar
                try:
                    espera = max(1, int((json.loads(e.read() or b"{}").get("parameters") or {}).get("retry_after") or 3))
                except Exception:      # noqa: BLE001  (si no se entiende, lo de siempre)
                    espera = 3
            if time.monotonic() + espera >= fin:
                raise
            time.sleep(espera)
            continue
        except (OSError, ValueError, http.client.HTTPException):    # sin red, respuesta cortada o ilegible: pasajero
            if ultimo or time.monotonic() + 3 >= fin:
                raise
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
    varios = ValueError("han escrito al bot varios chats: para no guardar el de otra persona, escríbele solo tú y vuelve a pulsar")
    if telegram_bot.escuchando == a["telegram_token"] or telegram_bot.ultimo_chat or telegram_bot.chats_sin_configurar:
        # el bot de órdenes está escuchando: él ve los mensajes (pedirlos aparte daría «409 Conflict»)
        recientes = {c for c, t in telegram_bot.chats_sin_configurar.items() if time.time() - t < 900}
        if len(recientes) > 1:
            telegram_bot.chats_sin_configurar.clear()
            raise varios
        if recientes:
            return recientes.pop()
        if telegram_bot.ultimo_chat and telegram_bot.ultimo_chat == str(a.get("telegram_chat") or ""):
            return telegram_bot.ultimo_chat          # ya configurado: el bot solo atiende a tu chat
        raise ValueError("nadie ha escrito al bot en los últimos 15 minutos: escríbele algo y vuelve a pulsar")
    url = f"https://api.telegram.org/bot{a['telegram_token']}/getUpdates"
    try:
        with urllib.request.urlopen(url, timeout=20) as r:
            res = json.load(r).get("result", [])
    except urllib.error.HTTPError as e:
        if e.code == 409:                # el bot de órdenes acaba de ponerse a leer los mensajes
            raise ValueError("el bot está leyendo los mensajes: escríbele algo y vuelve a pulsar en unos segundos") from None
        raise
    # solo lo de los últimos 15 minutos: Telegram guarda hasta 24 h y un mensaje de hace horas puede ser de otra persona
    chats = [str(m["chat"]["id"]) for u in res
             if (m := u.get("message") or u.get("channel_post")) and time.time() - m.get("date", 0) < 900]
    if len(set(chats)) > 1:
        raise varios
    if chats:
        return chats[-1]
    raise ValueError("no hay mensajes de los últimos 15 minutos: escribe algo a tu bot en Telegram y reintenta")


def correo(asunto, texto, a=None):
    a = a or ajustes.carga()
    if not (a["smtp_servidor"] and a["correo_destino"]):
        raise FaltaAjuste("falta el servidor SMTP o el correo de destino")
    m = EmailMessage()
    m["Subject"], m["From"], m["To"] = asunto, a["smtp_usuario"] or a["correo_destino"], a["correo_destino"]
    m.set_content(texto)
    try:
        puerto = int(a["smtp_puerto"] or 587)
    except (TypeError, ValueError):
        raise FaltaAjuste("el puerto del correo no es un número: revísalo en Ajustes") from None
    s = smtplib.SMTP_SSL(a["smtp_servidor"], puerto, timeout=25, context=ssl.create_default_context()) if puerto == 465 else smtplib.SMTP(a["smtp_servidor"], puerto, timeout=25)
    with s:                           # se cierra pase lo que pase (también si el servidor no admite STARTTLS)
        if puerto != 465:
            s.starttls(context=ssl.create_default_context())
        if a["smtp_usuario"]:
            s.login(a["smtp_usuario"], a["smtp_clave"])
        s.send_message(m)


SIN_REINTENTO = " (no se reintenta)"     # marca de un error que no se arregla insistiendo (envia la pone; permanente la lee)


def _definitivo(e):
    """¿Este error no se arregla insistiendo? Por su tipo y su código, no por su texto. Solo lo que seguro lo es: falta algo
    en Ajustes; Telegram rechaza el mensaje o responde 4xx salvo 429 (token revocado, chat que no existe…); el correo no
    acepta tu contraseña (535) o la dirección de destino no existe (5.1.x). En la duda, se reintenta: una respuesta
    ilegible, un 454 «inténtalo luego», el cupo diario de Gmail (550 5.4.5) o el buzón lleno se arreglan solos."""
    if isinstance(e, (FaltaAjuste, RuntimeError, smtplib.SMTPNotSupportedError)):      # el servidor no admite lo que hace falta
        return True
    if isinstance(e, urllib.error.HTTPError):
        return 400 <= e.code < 500 and e.code != 429
    if isinstance(e, smtplib.SMTPAuthenticationError):
        return e.smtp_code == 535
    if isinstance(e, smtplib.SMTPRecipientsRefused):
        return bool(e.recipients) and all(c in (550, 553) and b"5.1." in (m or b"") for c, m in e.recipients.values())
    return False


def permanente(error):
    """¿El error que devolvió envia es de los que no se arreglan insistiendo?"""
    return bool(error) and error.endswith(SIN_REINTENTO)


def envia(canales, asunto, texto):
    """Envía por los canales pedidos que existen (CANALES: 'telegram', 'correo'; el resto se ignora). Devuelve
    {canal: error|None}."""
    informe = {}
    for c in (k for k in canales if k in CANALES):
        try:
            if c == "telegram":
                telegram(f"{asunto}\n\n{texto}")
            elif c == "correo":
                correo(asunto, texto)
            else:
                continue
            informe[c] = None
        except Exception as e:
            informe[c] = (str(e) or e.__class__.__name__)[:120] + (SIN_REINTENTO if _definitivo(e) else "")
    return informe
