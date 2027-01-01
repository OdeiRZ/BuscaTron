"""Órdenes por Telegram: escribe al bot y contesta. Solo obedece al chat configurado en Ajustes; cualquier otro se ignora.
  /buscar <texto>   busca en tus tiendas y responde con los 5 productos más baratos
  /vigiladas        tus búsquedas vigiladas, su última revisión y la próxima
  /revisar          revisa ahora todas las búsquedas vigiladas activas (los avisos llegan como siempre)
  /ayuda            esta ayuda"""
import json
import threading
import time
import traceback
import urllib.parse
import urllib.request

from . import ajustes, motor, notifica, seguimiento, servicio

ultimo_chat = None          # último chat que escribió al bot (lo usa «Detectar chat» en Ajustes)
chats_sin_configurar = {}   # chat → cuándo escribió, mientras no hay chat en Ajustes (si hay más de uno, no se adivina)
escuchando = None           # el token cuyos mensajes lee el bot (entonces «Detectar chat» no los pide aparte)
ORDEN_CADUCA = 600          # una orden de hace más (BuscaTron estaba apagado) no se hace sin que la pidas otra vez
_ocupado = threading.Lock()
_revisando = threading.Lock()   # /revisar, de uno en uno
AYUDA = ("BuscaTron te responde aquí:\n"
         "/buscar civil war — busca en tus tiendas y te manda los 5 productos más baratos\n"
         "/vigiladas — tus búsquedas vigiladas y cuándo se revisan\n"
         "/revisar — revisa ahora todas tus búsquedas vigiladas\n"
         "/ayuda — esta ayuda")
ORDENES = [("buscar", "Buscar un producto en tus tiendas"), ("vigiladas", "Ver tus búsquedas vigiladas"),
           ("revisar", "Revisar ahora las búsquedas vigiladas"), ("ayuda", "Qué puedo hacer")]


def _api(token, metodo, datos=None, timeout=20):
    url = f"https://api.telegram.org/bot{token}/{metodo}"
    cuerpo = urllib.parse.urlencode(datos).encode() if datos else None
    with urllib.request.urlopen(urllib.request.Request(url, data=cuerpo), timeout=timeout) as r:
        return json.load(r)


def responde(texto):
    notifica.telegram(texto)                # si es largo, notifica lo parte en varios mensajes


def _hora(ts):
    return time.strftime("%d/%m %H:%M", time.localtime(ts)) if ts else "nunca"


def buscar(texto):
    if servicio.saliendo():
        return responde("BuscaTron se está reiniciando: vuelve a escribirme en un minuto.")
    if not _ocupado.acquire(blocking=False):
        return responde("Ya estoy con otra búsqueda; espera a que termine.")
    try:
        responde(f"Buscando «{texto}» en tus tiendas… (suele tardar 1 o 2 minutos)")
        with servicio.trabajo("telegram"):
            res, informe = motor.buscar(texto, ocultar_agotados=True, idioma="castellano", automatica=True)    # sin ventanas
        grupos = seguimiento.agrupa(res)
        if not grupos:
            return responde(f"No he encontrado «{texto}» en tus tiendas (en castellano y con stock).")
        nombres = seguimiento._nombres()
        lineas = [f"«{texto}»: {seguimiento.productos(res)}. Los 5 más baratos:"]
        lineas += [seguimiento.linea_grupo(g, nombres=nombres) for g in grupos[:5]]
        responde("\n\n".join(lineas))
    finally:
        _ocupado.release()


def vigiladas():
    l = seguimiento.lista()
    if not l:
        return responde("No tienes búsquedas vigiladas. Créalas en la pestaña Vigiladas de BuscaTron.")
    lineas = []
    for s in l:
        if s["activo"]:
            prox = _hora(s["ultima"] + s["cada_horas"] * 3600) if s["ultima"] else "ahora"
            lineas.append(f"👁️ {s['nombre']}\nÚltima revisión: {_hora(s['ultima'])} — {s['estado'] or 'sin datos'}\nPróxima: {prox}")
        else:
            lineas.append(f"⏸️ {s['nombre']} (en pausa)")
    responde("\n\n".join(lineas))


def revisar():
    activas = [s for s in seguimiento.lista() if s["activo"]]
    if not activas:
        return responde("No hay búsquedas vigiladas activas.")
    if servicio.saliendo():
        return responde("BuscaTron se está reiniciando: vuelve a escribirme en un minuto.")
    if not _revisando.acquire(blocking=False):     # dos /revisar seguidos revisaban dos veces las mismas tiendas
        return responde("Ya estoy revisando tus vigiladas; espera a que termine.")
    try:
        responde(f"Revisando {len(activas)} búsqueda(s) vigilada(s), de una en una. Los avisos te llegarán como siempre.")
        saltadas, falladas = [], []
        for s in activas:
            if servicio.saliendo():
                return responde("BuscaTron se está reiniciando: he parado la revisión. Vuelve a escribirme en un minuto.")
            try:
                if seguimiento.revisa(s["id"], automatica=True).get("ocupado"):     # automática: respeta los captchas recientes
                    saltadas.append(s["nombre"])
            except Exception as e:      # noqa: BLE001  (una que falla no deja sin revisar las demás)
                print("Telegram:", s["nombre"], repr(e), flush=True)
                falladas.append(s["nombre"])
        responde("Revisión terminada." + (f" No he repetido {', '.join(saltadas)}: ya se estaba revisando." if saltadas else "")
                 + (f" No he podido revisar {', '.join(falladas)}." if falladas else ""))
    finally:
        _revisando.release()


def atiende(texto):
    """Interpreta un mensaje del usuario."""
    t = (texto or "").strip()
    if not t:
        return
    orden, _, resto = t.partition(" ")
    orden = orden.split("@")[0].lower()
    if orden in ("/start", "/ayuda", "/help"):
        return responde(AYUDA)
    if orden == "/vigiladas":
        return vigiladas()
    if orden == "/revisar":
        return revisar()
    if orden == "/buscar":
        return buscar(resto.strip()) if any(ch.isalnum() for ch in resto) else responde("Dime qué buscar, por ejemplo: /buscar civil war")
    if t.startswith("/"):
        return responde("No conozco esa orden.\n\n" + AYUDA)
    # Solo con /buscar: un «gracias» u «ok» consultaba tus tiendas una a una
    return responde(f"Para buscarlo, escríbeme: /buscar {t[:60]}\n\n" + AYUDA)


def _bucle():
    global ultimo_chat, escuchando
    offset, menu_puesto, primera = None, None, True
    while True:
        try:
            a = ajustes.carga()
            token = a.get("telegram_token")
            if not token:
                time.sleep(30)
                continue
            if menu_puesto != token:                     # el menú «/» de Telegram con las órdenes
                _api(token, "setMyCommands", {"commands": json.dumps([{"command": c, "description": d} for c, d in ORDENES])})
                menu_puesto, offset, primera = token, None, True     # otro bot: su numeración de mensajes empieza de nuevo
            recien = primera                            # la primera lectura trae lo escrito con BuscaTron apagado
            datos = {"timeout": 50, **({"offset": offset} if offset else {})}
            r = _api(token, "getUpdates", datos, timeout=65)
            # una tanda llena (100, lo más que da Telegram) deja más de antes de arrancar para la siguiente
            escuchando, primera = token, primera and len(r.get("result", [])) >= 100
        except Exception:
            time.sleep(15)
            continue
        for u in r.get("result", []):
            offset = u["update_id"] + 1
            m = u.get("message") or {}
            if not m.get("chat"):
                continue
            chat, tuyo = str(m["chat"]["id"]), str(a.get("telegram_chat") or "")
            cuando = m.get("date") or time.time()        # cuándo se escribió (al arrancar llegan mensajes de hasta 24 h)
            if not tuyo:                                  # aún sin chat: es el que «Detectar chat» guardará (no obedece a nadie)
                ultimo_chat = chat
                chats_sin_configurar[chat] = cuando
                continue
            if chat != tuyo:
                continue                                  # solo obedece a tu chat (y un desconocido nunca pasa por «Detectar chat»)
            ultimo_chat = chat
            texto = m.get("text", "")
            if recien and time.time() - cuando > ORDEN_CADUCA:     # escrita con BuscaTron apagado: no se hace horas después
                if texto.startswith("/"):
                    threading.Thread(target=_protegido_aviso, args=(texto, time.time() - cuando), daemon=True).start()
                continue
            threading.Thread(target=_protegido, args=(texto,), daemon=True).start()


def _protegido_aviso(texto, hace):
    try:
        responde(f"No hago «{texto[:40]}»: me lo escribiste hace {motor._cuando(hace)}, con BuscaTron apagado. "
                 "Vuelve a enviarlo si aún lo quieres.")
    except Exception:
        pass


def _protegido(texto):
    try:
        atiende(texto)
    except Exception as e:
        traceback.print_exc()
        try:
            responde(f"No he podido hacerlo: {str(e)[:150]}")
        except Exception:
            pass


def arranca():
    threading.Thread(target=_bucle, daemon=True, name="telegram").start()
