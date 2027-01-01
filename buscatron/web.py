"""Interfaz web (solo biblioteca estándar). Accesible desde la red local con filtro de IP y PIN opcional."""
import hmac
import ipaddress
import json
import os
import re
import shutil
import socket
import subprocess
import sys
import threading
import time
import traceback
import urllib.request
import webbrowser
from hashlib import sha256
from http.server import ThreadingHTTPServer, BaseHTTPRequestHandler
from urllib.parse import parse_qs, urlparse

from . import (ajustes, arranque, busquedas, extract, fetch, historico, importar, motor, notifica, ocr, programador, progreso, referencia,
               seguimiento, servicio, telegram_bot, tiendas as cfg)

TAILSCALE = ipaddress.ip_network("100.64.0.0/10")
MAX_FALLOS, VENTANA_FALLOS = 5, 300      # intentos de PIN fallidos por IP y ventana (segundos)
_fallos = {}
_servidor = {"host": "127.0.0.1", "puerto": 8790}
TRABAJOS = {}                 # búsquedas en curso o recién terminadas: {id: {estado, resp, error, ts}}
_cerrojo_trabajos = threading.Lock()
MAX_CUERPO = 20 * 1024 * 1024    # lo más que se acepta en una petición (una página pegada entera cabe de sobra)
VIDA_TRABAJO = 3600           # segundos que se guarda el resultado de una búsqueda para recogerlo

LOGIN = """<!doctype html><html lang="es"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1"><title>BuscaTron · Acceso</title>
<style>:root{color-scheme:light dark;--bg:#f5efe4;--card:#fffcf6;--tx:#211c16;--bd:#e3d8c5;--ac:#c4421b}
@media(prefers-color-scheme:dark){:root{--bg:#14120f;--card:#201c17;--tx:#f1eadf;--bd:#332d25;--ac:#ff7f50}}
*{box-sizing:border-box}body{margin:0;min-height:100vh;display:grid;place-items:center;background:var(--bg);color:var(--tx);font:16px system-ui,sans-serif;padding:16px}
form{background:var(--card);border:1px solid var(--bd);border-radius:18px;padding:22px;width:100%;max-width:340px;text-align:center}
h1{margin:0 0 4px;font-size:22px}p{margin:0 0 16px;color:#8a7f6f;font-size:14px}
input,button{width:100%;min-height:46px;border-radius:10px;font:inherit;font-size:18px}
input{border:1px solid var(--bd);background:var(--bg);color:var(--tx);text-align:center;letter-spacing:4px;padding:0 12px}
button{margin-top:10px;border:0;background:var(--ac);color:#fff;font-weight:600;cursor:pointer}#e{color:#b42318;min-height:20px;margin-top:8px;font-size:14px}</style></head>
<body><form id="f"><h1>BuscaTron</h1><p>Introduce el PIN para entrar</p>
<input id="p" type="password" inputmode="numeric" autocomplete="current-password" autofocus aria-label="PIN"><button>Entrar</button><div id="e"></div></form>
<script>document.getElementById('f').onsubmit=async e=>{e.preventDefault();const r=await fetch('/api/login',{method:'POST',body:JSON.stringify({pin:document.getElementById('p').value})});
if(r.ok){location.reload();}else{const j=await r.json();document.getElementById('e').textContent=j.error||'Error';document.getElementById('p').value='';}};</script></body></html>"""


def _pagina():
    with open(os.path.join(os.path.dirname(__file__), "pagina.html"), encoding="utf-8") as f:
        return f.read()


def _archivo(nombre, tipo):
    def lee():
        with open(os.path.join(os.path.dirname(__file__), nombre), "rb") as f:
            return f.read(), tipo
    return lee


MANIFIESTO = {"name": "BuscaTron", "short_name": "BuscaTron", "description": "Compara precios en tus tiendas",
              "start_url": "/", "scope": "/", "display": "standalone", "background_color": "#1f2a30", "theme_color": "#1f2a30", "lang": "es",
              "icons": [{"src": "/icono-192.png", "sizes": "192x192", "type": "image/png"},
                        {"src": "/icono-512.png", "sizes": "512x512", "type": "image/png"},
                        {"src": "/icono-512.png", "sizes": "512x512", "type": "image/png", "purpose": "maskable"}],
              # «Compartir» → BuscaTron en el móvil (con la app instalada): el texto seleccionado de una tienda llega a «Pegar resultados»
              "share_target": {"action": "/compartir", "method": "POST", "enctype": "application/x-www-form-urlencoded",
                               "params": {"title": "title", "text": "text", "url": "url"}}}
COMPARTIDO = {}           # lo último que se compartió con BuscaTron, hasta que la página lo recoge
SW = b"self.addEventListener('install',e=>self.skipWaiting());self.addEventListener('activate',e=>self.clients.claim());" \
     b"self.addEventListener('fetch',()=>{});"   # sin caché: los precios tienen que venir siempre en directo
ESTATICOS = {"/manifest.webmanifest": lambda: (json.dumps(MANIFIESTO, ensure_ascii=False).encode(), "application/manifest+json; charset=utf-8"),
             "/sw.js": lambda: (SW, "text/javascript; charset=utf-8"),
             "/icono-192.png": _archivo("icono-192.png", "image/png"), "/icono-512.png": _archivo("icono-512.png", "image/png"),
             "/apple-touch-icon.png": _archivo("icono-192.png", "image/png")}


def _num(v):
    v = "" if v is None else str(v).replace(",", ".").strip()     # null en el JSON = campo vacío (antes: «'None'»)
    return float(v) if v else None


def ip_permitida(ip):
    """Solo equipos de la red local (o Tailscale): nunca direcciones públicas."""
    try:
        a = ipaddress.ip_address(ip.split("%")[0])
    except ValueError:
        return False
    if isinstance(a, ipaddress.IPv6Address) and a.ipv4_mapped:
        a = a.ipv4_mapped
    return a.is_loopback or a.is_private or a in TAILSCALE


def es_local(ip):
    try:
        return ipaddress.ip_address(ip.split("%")[0]).is_loopback
    except ValueError:
        return False


def token_sesion(pin):
    return hmac.new(ajustes.secreto().encode(), pin.encode(), sha256).hexdigest()


def busca(c):
    """Hace la búsqueda y devuelve la respuesta (y la guarda como búsqueda reciente)."""
    if servicio.saliendo():
        raise ValueError("BuscaTron se está reiniciando: vuelve a buscar en unos segundos")
    with servicio.trabajo("busqueda"):
        return _busca(c)


def _busca(c):
    if not motor.extract.normaliza(str(c.get("q") or "")).strip():     # solo símbolos: cualquier producto «encajaría»
        raise ValueError("Escribe qué quieres buscar")
    res, inf = motor.buscar(c.get("q", "").strip(), c.get("incluir", ""), c.get("excluir", ""),
                            bool(c.get("sin_agotados", True)), c.get("tiendas"),
                            _num(c.get("pmin", "")), _num(c.get("pmax", "")),
                            castellano=bool(c.get("castellano", True)), idioma=c.get("idioma") if c.get("idioma") in motor.MODOS_IDIOMA else None,
                            preventas=bool(c.get("preventas")), con_envio=bool(c.get("con_envio")), segunda_mano=bool(c.get("segunda_mano")),
                            abierta=bool(c.get("abierta")), region=c.get("region") if c.get("region") in ("es", "ue", "mundo") else "es",
                            paginas=int(_num(c.get("paginas", "")) or 0) or None, alguna=str(c.get("alguna") or ""))
    resp = {"resultados": res[:1000], "total": len(res), "informe": inf,          # la página agrupa y enseña los N primeros
            "webs": sorted({x["tienda"] for x in res if x.get("origen") == "web"})}
    if c.get("guardar", True) and c.get("q", "").strip():        # se recuerda para no tener que repetirla
        resp["id"], resp["ts"] = busquedas.guarda(c, resp)
    return resp


def recoge_compartido():
    """Lo compartido desde el móvil (una sola vez y si es reciente)."""
    d = dict(COMPARTIDO)
    COMPARTIDO.clear()
    return d if d and time.time() - d.get("ts", 0) < 600 else {}


def lanza_busqueda(c):
    """Empieza una búsqueda en segundo plano y devuelve su número al instante. La página la consulta con
    /api/trabajo: así, si el móvil corta la conexión (pantalla bloqueada, otra app, recarga), la búsqueda sigue."""
    tid = os.urandom(8).hex()
    clave = str(c.pop("clave", "") or "")[:64]      # la pone la página en cada búsqueda; un reintento lleva la misma
    sin_clave = not clave                           # una página de antes de la clave (abierta en el móvil): la búsqueda misma
    if sin_clave:
        clave = "=" + json.dumps({k: v for k, v in c.items() if k != "asincrono"}, sort_keys=True, ensure_ascii=False)
    with _cerrojo_trabajos:
        ahora = time.time()
        for k in [k for k, v in TRABAJOS.items() if ahora - v["ts"] > VIDA_TRABAJO]:
            del TRABAJOS[k]
        # El reintento de una búsqueda ya lanzada (la página no recibió la respuesta): se sigue esa, no se lanza otra
        ya = next((k for k, v in TRABAJOS.items() if v.get("clave") == clave
                   and not (sin_clave and (v["estado"] != "buscando" or ahora - v["ts"] > 60))), None)   # sin clave: la del mismo minuto
        if ya:
            return {"trabajo": ya}
        TRABAJOS[tid] = {"estado": "buscando", "ts": ahora, "clave": clave}

    def corre():
        try:
            with progreso.tarea(f"busqueda:{tid}", "busqueda", (c.get("q") or "").strip() or "Búsqueda"):
                r = {"estado": "hecho", "resp": busca(c)}
        except Exception as e:                       # noqa: BLE001  (se le cuenta a la página)
            r = {"estado": "error", "error": str(e) or e.__class__.__name__}
        with _cerrojo_trabajos:
            TRABAJOS[tid].update(r, ts=time.time())
    threading.Thread(target=corre, daemon=True, name="busqueda-" + tid).start()
    return {"trabajo": tid}


def estado_trabajo(tid):
    with _cerrojo_trabajos:
        t = TRABAJOS.get(tid)
        if not t:
            return {"estado": "desconocido"}          # p. ej. BuscaTron se reinició: la página recurre a la última guardada
        return {k: v for k, v in t.items() if k not in ("ts", "clave")}


# Parámetros con los que las tiendas suelen llevar lo buscado en la dirección
PARAM_BUSQUEDA = ("search_query", "search_value", "search_text", "search", "query", "keywords", "keyword", "txtbusqueda",
                  "busqueda", "buscar", "q", "_nkw", "term", "k", "s", "text")       # los más claros primero


def _con_hueco(entrada):
    """La dirección de una búsqueda hecha en la tienda con el texto buscado cambiado por {q}; igual si no se reconoce."""
    m = re.match(r"([^?#]*\?)([^#]*)(#.*)?$", entrada)
    if not m:
        return entrada
    partes = m.group(2).split("&")
    claves = [p.partition("=")[0].lower() for p in partes]
    for nombre in PARAM_BUSQUEDA:
        for i, par in enumerate(partes):
            k, _, v = par.partition("=")
            if claves[i] == nombre and re.search(r"[A-Za-z]", v):     # con letras: no un orden o una página
                partes[i] = k + "={q}"
                return m.group(1) + "&".join(partes) + (m.group(3) or "")
    return entrada


def _misma_web(a, b):
    """¿Dos hosts son la misma web? «ecomimos.com» y «www.ecomimos.com» lo son."""
    return cfg.sin_www(a) == cfg.sin_www(b)


def nombre_ajeno(h):
    """¿Este nombre (de «Origin» o de «Host») NO es de este equipo? Vale: su nombre, «localhost», su nombre en tu tailnet
    («odei-pc-gaming.tailXXXX.ts.net»; no cualquier *.ts.net) y las IP locales, de tu red o de tailscale (100.x)."""
    h = (h or "").lower()
    equipo = socket.gethostname().lower()
    if h in ("localhost", equipo) or (h.endswith(".ts.net") and h.split(".")[0] == equipo):
        return False
    try:
        ip = ipaddress.ip_address(h)
        return not (ip.is_private or ip.is_loopback or ip in TAILSCALE)
    except ValueError:
        return True


def analiza_direccion(entrada):
    """Devuelve (host, plantilla|None). Admite 'tienda.es' o una URL de búsqueda con {q}."""
    entrada = entrada.strip()
    plantilla = None
    if "{q}" not in entrada:
        entrada = _con_hueco(entrada)       # una búsqueda hecha a mano («…/?q=Marvel+Champions»): su texto pasa a ser {q}
    if "{q}" in entrada:
        plantilla = entrada if entrada.startswith("http") else "https://" + entrada
        host = urlparse(plantilla).netloc
    else:
        host = entrada.replace("https://", "").replace("http://", "")
        host = re.split(r"[/?#]", host)[0].strip()
    if not host or "." not in host:
        raise ValueError("dirección no válida")
    return host, plantilla


def direcciones_red():
    """Direcciones IPv4 de este equipo, la de la Wi-Fi/LAN principal primero."""
    ips = []
    try:
        s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        s.connect(("10.255.255.255", 1))
        ips.append(s.getsockname()[0])
        s.close()
    except OSError:
        pass
    try:
        ips += [r[4][0] for r in socket.getaddrinfo(socket.gethostname(), None, socket.AF_INET)]
    except OSError:
        pass
    vistas = []
    for i in ips:
        if i not in vistas and not i.startswith(("127.", "169.254.")):
            vistas.append(i)
    return [{"ip": i, "tipo": "Tailscale" if ipaddress.ip_address(i) in TAILSCALE else "red local"} for i in vistas]


_https = {"ts": 0, "url": None}


def direccion_https(puerto):
    """La dirección HTTPS de Tailscale que lleva a BuscaTron (si se publicó con «tailscale serve»), o None.
    Se consulta como mucho una vez cada 10 minutos."""
    if time.time() - _https["ts"] < 600:
        return _https["url"]
    url = None
    exe = shutil.which("tailscale") or os.path.expandvars(r"%ProgramFiles%\Tailscale\tailscale.exe")
    if os.path.exists(exe):
        try:
            r = subprocess.run([exe, "serve", "status", "--json"], capture_output=True, text=True, timeout=5,
                               creationflags=0x08000000 if os.name == "nt" else 0)      # sin ventana
            for host, w in (json.loads(r.stdout or "{}").get("Web") or {}).items():
                if any(h.get("Proxy", "").rstrip("/") in (f"http://127.0.0.1:{puerto}", f"http://localhost:{puerto}")
                       for h in (w.get("Handlers") or {}).values()):
                    url = "https://" + host.removesuffix(":443")
                    break
        except (OSError, ValueError, subprocess.SubprocessError):
            pass
    _https.update(ts=time.time(), url=url)
    return url



def _historial(q):
    """El historial de un producto (grupo) o de una oferta (url). Desde una vigilada (seg), solo lo que ella contaría."""
    if q.get("grupo"):
        return motor.historial_producto(q["grupo"][0], seguimiento.filtro_historial(q.get("seg", [""])[0]))
    return motor.historial_de(q.get("url", [""])[0])

class Handler(BaseHTTPRequestHandler):
    def _enviar(self, cuerpo, tipo, codigo=200, cabeceras=None):
        self.send_response(codigo)
        self.send_header("Content-Type", tipo)
        self.send_header("Content-Length", str(len(cuerpo)))
        self.send_header("Cache-Control", "no-store")
        for k, v in (cabeceras or {}).items():
            self.send_header(k, v)
        try:
            self.end_headers()
            self.wfile.write(cuerpo)
        except ConnectionError:           # el móvil cortó la conexión a medias (pantalla bloqueada, otra app…): no es un fallo
            self.close_connection = True

    def _json(self, obj, codigo=200, cabeceras=None):
        self._enviar(json.dumps(obj, ensure_ascii=False).encode(), "application/json; charset=utf-8", codigo, cabeceras)

    def _estado(self):
        """'ok' | 'denegado' (IP no permitida) | 'pin' (falta iniciar sesión)."""
        ip = self.client_address[0]
        if not ip_permitida(ip):
            return "denegado"
        if es_local(ip) and not self.headers.get("X-Forwarded-For") and not self.headers.get("Tailscale-User-Login"):
            return "ok"                  # este equipo (por tailscale serve también se llega desde 127.0.0.1, pero con esas cabeceras)
        pin = ajustes.carga()["pin"]
        if not pin:
            return "ok"
        for parte in self.headers.get("Cookie", "").split(";"):
            k, _, v = parte.strip().partition("=")
            if k == "bt_sesion" and hmac.compare_digest(v.encode(), token_sesion(pin).encode()):
                return "ok"
        return "pin"

    def do_GET(self):
        if self._host_ajeno():
            return self._enviar("Acceso no permitido.".encode(), "text/plain; charset=utf-8", 403)
        est = self._estado()
        if est == "denegado":
            return self._enviar("Acceso no permitido desde esta red.".encode(), "text/plain; charset=utf-8", 403)
        estatico = ESTATICOS.get(urlparse(self.path).path)
        if estatico:                                   # manifiesto e iconos de la app (también antes del PIN)
            return self._enviar(*estatico())
        if est == "pin":
            if self.path.startswith("/api/"):
                return self._json({"error": "pin"}, 401)
            return self._enviar(LOGIN.encode(), "text/html; charset=utf-8")
        url = urlparse(self.path)
        rutas = {"/api/tiendas": cfg.carga, "/api/progreso": progreso.lista, "/api/rebajas": lambda: historico.proxima_campana(), "/api/compartido": recoge_compartido, "/api/milista": seguimiento.mi_lista, "/api/seguimientos": seguimiento.lista, "/api/avisos": seguimiento.avisos,
                 "/api/ajustes": ajustes.publico, "/api/red": self._red, "/api/avisos_vistos": lambda: {"hasta": seguimiento.marca_vistos(0)},
                 "/api/arranque": lambda: {"disponible": arranque.disponible(), "activo": arranque.activo()},
                 "/api/historial": lambda: _historial(parse_qs(url.query)),
                 "/api/objetivos": lambda: [dict(o, vigilan=seguimiento.cubren(o["titulo"], o["precio"])) for o in motor.objetivos().values()],
                 "/api/servicio": servicio.estado, "/api/historico_vigiladas": referencia.por_vigilada,
                 "/api/referencia": lambda: referencia.resumen("vigiladas" if parse_qs(url.query).get("ambito") == ["vigiladas"] else "avisos",
                                                            (parse_qs(url.query).get("estado") or ["activas"])[0]),
                 "/api/vigilan": lambda: seguimiento.cubren(parse_qs(url.query)["titulo"][0], _num(parse_qs(url.query).get("precio", [""])[0])),
                 "/api/busquedas": lambda: (busquedas.obtiene(int(parse_qs(url.query)["id"][0])) or {"error": "búsqueda no encontrada"})
                 if "id" in parse_qs(url.query) else busquedas.lista()}
        if url.path in rutas:
            try:
                return self._json(rutas[url.path]())
            except (ValueError, KeyError) as e:
                return self._json({"error": str(e) or "datos no válidos"}, 400)
            except Exception as e:              # noqa: BLE001
                return self._fallo(e)
        if url.path.startswith("/api/"):
            return self._json({"error": "no existe"}, 404)
        self._enviar(_pagina().encode(), "text/html; charset=utf-8")

    def _host_ajeno(self):
        """¿La petición trae en «Host» un nombre que no es de este equipo? Una web puede hacer que su nombre apunte a
        127.0.0.1 (DNS rebinding) y leer la API desde tu propio navegador: sin esto, las GET no miraban nada."""
        h = (self.headers.get("Host") or "").strip().lower()
        if not h:
            return False
        h = h[1:h.index("]")] if h.startswith("[") and "]" in h else h.rsplit(":", 1)[0] if h.count(":") == 1 else h
        return nombre_ajeno(h)

    def _origen_ajeno(self):
        """¿Petición enviada por otra web abierta en el navegador (Origin de fuera)? La página propia manda su mismo
        origen; el móvil llega por la red local o por tailscale (*.ts.net)."""
        origen = self.headers.get("Origin")
        if not origen:
            return False
        if origen.strip().lower() == "null":       # iframe aislado o redirección: no es la página propia
            return True
        return nombre_ajeno((urlparse(origen).hostname or "").lower())

    def _compartir(self):
        """Lo que llega del menú «Compartir» del móvil: se guarda y se abre la página, que lo pone en «Pegar resultados».
        No ejecuta nada (lo revisas y pulsas Guardar), así que no pasa por la comprobación de origen."""
        n = self.headers.get("Content-Length") or "0"
        largo = min(int(n), MAX_CUERPO) if n.isdigit() else 0
        datos = parse_qs(self.rfile.read(largo).decode("utf-8", "replace"))
        COMPARTIDO.clear()
        COMPARTIDO.update({k: (datos.get(k) or [""])[0][:MAX_CUERPO] for k in ("title", "text", "url")}, ts=time.time())
        self.send_response(303)
        self.send_header("Location", "/#compartido")
        self.send_header("Content-Length", "0")
        self.end_headers()

    def do_POST(self):
        if self._host_ajeno():
            return self._json({"error": "acceso no permitido"}, 403)
        est = self._estado()
        if self.path == "/compartir" and est == "ok":
            return self._compartir()
        if est == "denegado" or self._origen_ajeno():
            return self._json({"error": "acceso no permitido"}, 403)
        try:
            largo = int(self.headers.get("Content-Length", 0))
            if largo > MAX_CUERPO:
                return self._json({"error": "demasiado texto de una vez: pega menos resultados"}, 413)
            cuerpo = json.loads(self.rfile.read(largo) or b"{}")
            if self.path == "/api/login":
                return self._login(cuerpo)
            if est == "pin":
                return self._json({"error": "pin"}, 401)
            return self._json(self._post(self.path, cuerpo))
        except (ValueError, KeyError) as e:
            return self._json({"error": str(e) or "datos no válidos"}, 400)
        except Exception as e:                  # noqa: BLE001  (p. ej. una web que no responde: se cuenta en vez de colgar la página)
            return self._fallo(e)

    def _fallo(self, e):
        traceback.print_exc()
        return self._json({"error": f"algo ha fallado: {str(e)[:150] or e.__class__.__name__}"}, 500)

    def _red(self):
        return {"escucha_red": _servidor["host"] not in ("127.0.0.1", "localhost"), "puerto": _servidor["puerto"],
                "direcciones": direcciones_red(), "pin": bool(ajustes.carga()["pin"]), "https": direccion_https(_servidor["puerto"])}

    def _login(self, c):
        ip, ahora = self.client_address[0], time.time()
        n, desde = _fallos.get(ip, (0, ahora))
        if ahora - desde > VENTANA_FALLOS:
            n, desde = 0, ahora
        if n >= MAX_FALLOS:
            return self._json({"error": "Demasiados intentos. Espera unos minutos."}, 429)
        pin = ajustes.carga()["pin"]
        if pin and hmac.compare_digest(str(c.get("pin", "")).encode(), pin.encode()):
            _fallos.pop(ip, None)
            return self._json({"ok": True}, 200, {
                "Set-Cookie": f"bt_sesion={token_sesion(pin)}; Path=/; Max-Age=2592000; HttpOnly; SameSite=Lax"})
        _fallos[ip] = (n + 1, desde)
        return self._json({"error": "PIN incorrecto"}, 401)

    def _post(self, ruta, c):
        if ruta == "/api/buscar" and c.get("solo_pegados"):
            c.pop("asincrono", None)
        if ruta == "/api/buscar" and c.get("asincrono"):
            return lanza_busqueda(c)
        if ruta == "/api/buscar":
            if c.get("solo_pegados"):         # refrescar lo pegado en pantalla: jamás una tienda que se consulte en directo
                c["tiendas"] = [t["host"] for t in cfg.carga() if t["host"] in (c.get("tiendas") or []) and (t.get("manual") or cfg.nunca(t["host"]))]
                if not c["tiendas"]:
                    return {"resultados": [], "total": 0, "informe": {}, "webs": []}
            return busca(c)
        if ruta == "/api/referencia":         # vincular a mano un producto con su ficha de Amazon (o quitar el vínculo)
            if c.get("extra"):                # añadir un producto de Amazon por su enlace, tenga o no stock
                return referencia.anade_extra(c["extra"], c.get("titulo", ""))
            if c.get("quitar_extra"):
                referencia.quita_extra(c["quitar_extra"])
                return {"ok": True}
            if c.get("quitar"):
                referencia.desvincula(c["clave"])
                return {"ok": True}
            return {"asin": referencia.vincula(c["clave"], c.get("enlace", ""), c.get("titulo", ""))}
        if ruta == "/api/servicio":           # reiniciar o cerrar, como en PixelatIA: nunca con un trabajo en marcha
            if c.get("accion") not in ("reiniciar", "cerrar"):
                raise ValueError("acción no válida")
            servicio.sale(c["accion"] == "reiniciar", _servidor.get("obj"))
            return {"ok": True}
        if ruta == "/api/ignorar":            # «ya lo tengo / no me interesa»
            if c.get("quitar"):
                motor.deja_de_ignorar(c["quitar"])
            elif (c.get("titulo") or "").strip():
                motor.ignora(c["titulo"].strip())
                return {"clave": motor.clave_producto(c["titulo"].strip()), "ignorados": list(motor.ignorados().values())}
            return {"ignorados": list(motor.ignorados().values())}
        if ruta == "/api/grafica":            # texto de la gráfica de camelcamelcamel que pegas tú (no se pide nada a su web)
            datos_img = ocr.decodifica(c.get("imagen", ""))
            texto = ocr.lee(datos_img)
            datos, reparado = historico.analiza(texto)
            problemas = historico.valida(texto, datos)
            px = ocr.ancho(datos_img)
            nota = f"La imagen es pequeña ({px} px de ancho): si algo no cuadra, amplía la gráfica." if 0 < px < 900 else ""
            asin = referencia.asin(f"/dp/{c.get('asin', '')}")
            guardado = bool(asin and datos.get("minimo") is not None and datos.get("maximo") is not None and not problemas)
            if guardado:                       # leído una vez: queda en la referencia de ese producto
                historico.guarda(asin, datos)
            if asin:
                historico.conserva_captura(asin, datos_img, guardado)
                historico.anota_lectura(asin, texto, problemas or ([] if datos else ["no se ha encontrado el mínimo ni el máximo"]), px, guardado)
            return {"texto": texto, "datos": datos, "problemas": problemas, "nota": nota, "guardado": guardado, "reparado": reparado,
                    "frases": historico.frases(datos) if datos and not problemas else []}
        if ruta == "/api/estado_tiendas":
            return motor.estado_tiendas()
        if ruta == "/api/objetivos":          # 🎯 precio objetivo de un producto
            if c.get("quitar"):
                motor.quita_objetivo(c["quitar"])
            elif c.get("grupo"):
                motor.pon_objetivo(c["grupo"], (c.get("titulo") or "").strip()[:200], _num(c.get("precio", "")))
            return list(motor.objetivos().values())
        if ruta == "/api/trabajo":
            return estado_trabajo(c.get("id", ""))
        if ruta == "/api/busquedas":
            accion = c.get("accion")
            if accion == "borrar":
                busquedas.borra(int(c["id"]))
            elif accion == "vaciar":
                busquedas.vacia()
            elif accion == "actualizar":
                busquedas.actualiza(int(c["id"]), c["resultados"])
            else:
                raise ValueError("acción no válida")
            return busquedas.lista()
        if ruta == "/api/tiendas":
            return self._tiendas(c)
        if ruta == "/api/seguimientos":
            accion = c.get("accion", "guardar")
            if accion == "borrar":
                seguimiento.borra(int(c["id"]))
            elif accion == "pausar":
                seguimiento.pausa(int(c["id"]), c.get("activo"))
            elif accion == "revisar":
                threading.Thread(target=seguimiento.revisa, args=(int(c["id"]),), daemon=True).start()
            else:
                seguimiento.guarda(c)
            return seguimiento.lista()
        if ruta == "/api/compra":             # la forma más barata de comprar varios juegos de Mi lista a la vez
            return seguimiento.compra_conjunta(c.get("grupos") or [])
        if ruta == "/api/avisos_vistos":      # el último aviso que ya has visto, igual en el PC y en el móvil
            return {"hasta": seguimiento.marca_vistos(int(c.get("hasta") or 0))}
        if ruta == "/api/avisos":
            if c.get("accion") == "vaciar":
                seguimiento.vacia_avisos()
            elif c.get("accion") == "borrar" and c.get("ids"):
                seguimiento.borra_avisos(c["ids"])
            elif c.get("accion") == "borrar":
                seguimiento.borra_aviso(int(c["id"]))
            return seguimiento.avisos()
        if ruta == "/api/arranque":           # solo desde este equipo: cambia el inicio de Windows del usuario
            if not es_local(self.client_address[0]) or self.headers.get("X-Forwarded-For"):   # tailscale serve llega como 127.0.0.1
                raise ValueError("el arranque con Windows solo se cambia desde el propio equipo")
            try:
                arranque.activa() if c.get("activar") else arranque.desactiva()
            except RuntimeError as e:
                raise ValueError(str(e))
            return {"disponible": arranque.disponible(), "activo": arranque.activo()}
        if ruta == "/api/agrupar":            # reagrupar en la página (búsqueda guardada, pegados) sin consultar tiendas
            return {"grupos": motor.grupos(c.get("titulos") or [], c.get("q") or "", c.get("alguna") or "")}
        if ruta == "/api/importar":           # productos pegados a mano de una tienda que no se puede consultar sola
            t = next((t for t in cfg.carga() if t["host"] == c.get("host")), None)
            consulta = (c.get("consulta") or "").strip()
            if not t or not consulta:
                raise ValueError("falta la tienda o la búsqueda")
            if not t.get("manual"):          # una tienda normal se consulta sola: pegar en ella dispararía consultas en directo
                raise ValueError("esa tienda se consulta sola: solo se pegan resultados de tiendas «No consultar automáticamente»")
            base = cfg.enlace_busqueda(t["plantilla"], consulta) if t.get("plantilla") else "https://" + t["host"] + "/"
            items = importar.parsea(c.get("texto", ""), consulta, base)
            n = importar.guarda(t["host"], consulta, items, base) if items else 0
            avisos = seguimiento.avisa_pegados(t["host"]) if n else 0    # que salgan ya en Avisos, sin esperar a la revisión
            return {"importados": n, "avisos": avisos, "ejemplos": [{"titulo": x["titulo"], "precio": x["precio"]} for x in items[:5]], "caduca_horas": importar.CADUCA_HORAS}
        if ruta == "/api/envio_detectar":     # pista a partir de la portada de la tienda; el usuario la revisa y guarda
            t = next((t for t in cfg.carga() if t["host"] == c.get("host")), None)
            if not t:
                raise ValueError("tienda no encontrada")
            if t.get("manual") or t.get("bloqueo") or cfg.nunca(t["host"]):     # «solo enlace»: BuscaTron no le pide nada
                raise ValueError("es una tienda que miras tú («solo enlace»): introduce su envío a mano")
            if motor.caida_hasta(t["host"]) > time.time():                     # espera tras no responder o rechazar
                raise ValueError("está en espera tras no responder o rechazar consultas: introduce su envío a mano o vuelve luego")
            if time.time() - motor._captchas().get(t["host"], 0) < motor.CAPTCHA_HORAS * 3600:   # no insistir contra su protección
                raise ValueError("pidió una comprobación humana hace poco: introduce su envío a mano o vuelve luego")
            st, h = fetch.get("https://" + c["host"] + "/")
            if st in (401, 403, 429):                                          # su rechazo cuenta, como en las búsquedas
                motor.registra_rechazo(t["host"], f"rechazó la portada (error {st})")
            if st != 200:
                raise ValueError(f"la portada no responde (HTTP {st}); introduce el envío a mano")
            return extract.detecta_envio(h)
        if ruta == "/api/ajustes":
            pin = c.get("pin")
            if pin not in (None, "", "********") and len(pin) < 4:
                raise ValueError("El PIN debe tener al menos 4 caracteres")
            ajustes.guarda({k: v for k, v in c.items() if k in ajustes.EDITABLES})     # nunca los internos (captchas, avisos vistos…)
            return ajustes.publico()
        if ruta == "/api/detectar_chat":
            ajustes.guarda({k: c[k] for k in ("telegram_token",) if k in c})
            ajustes.guarda({"telegram_chat": notifica.detectar_chat()})
            return ajustes.publico()
        if ruta == "/api/prueba_aviso":
            return notifica.envia(c.get("canales") or [],
                                  "BuscaTron · prueba", "Si lees esto, los avisos funcionan.")
        raise KeyError("no encontrado")

    def _tiendas(self, c):
        with cfg.cerrojo:                       # sin pisar lo que guarde a la vez una búsqueda en marcha
            return self._cambia_tiendas(c)

    def _cambia_tiendas(self, c):
        lista = cfg.carga()
        if c.get("anadir"):
            host, plantilla = analiza_direccion(c["anadir"])
            t = next((t for t in lista if _misma_web(t["host"], host)), None)      # con o sin «www.»: la misma tienda
            if t is None:
                t = {"host": host, "nombre": "", "activa": True, "plantilla": None}
                lista.append(t)
            if c.get("nombre", "").strip():
                t["nombre"] = c["nombre"].strip()
            if plantilla:
                t["plantilla"] = plantilla
            if c.get("manual"):                  # «No consultarla»; sin marcar, la que ya tenías se queda como estaba
                t["manual"] = True
            if c.get("tipo") == "segunda_mano":
                t["tipo"] = "segunda_mano"
        if c.get("editar"):  # nombre, dirección y modo «solo enlace» de una tienda existente
            t = next((t for t in lista if t["host"] == c["editar"]), None)
            if t is None:
                raise ValueError("tienda no encontrada")
            if "nombre" in c:
                t["nombre"] = c["nombre"].strip()
            if c.get("url", "").strip():
                host, plantilla = analiza_direccion(c["url"])
                otra = not _misma_web(host, t["host"])        # su búsqueda con «www.» sigue siendo la misma tienda (Ecomimos)
                if otra and t.get("bloqueo"):
                    raise ValueError("está bloqueada: reactívala antes de cambiar su dirección, o añade la web nueva como otra tienda")
                if otra:
                    if any(_misma_web(o["host"], host) for o in lista):
                        raise ValueError("ya existe una tienda con esa dirección")
                    t["host"], t["plantilla"] = host, None   # otra web: se vuelve a descubrir su buscador
                    t.pop("js", None)
                    t.pop("envio_auto", None)
                if plantilla:
                    t["plantilla"] = plantilla
            if "manual" in c:
                if t.get("bloqueo"):                 # bloqueada: sigue sin peticiones; tu elección vale al reactivarla
                    t["bloqueo"]["manual"] = bool(c["manual"])
                t["manual"] = bool(c["manual"]) or bool(t.get("bloqueo"))      # bloqueada: ninguna petición hasta reactivarla
            for campo in ("envio", "envio_gratis"):      # gastos de envío de la tienda (vacío = no se sabe)
                if campo in c:
                    t[campo] = _num(c[campo]) if str(c[campo]).strip() else None
        if c.get("borrar"):
            t = next((t for t in lista if t["host"] == c["borrar"]), None)
            if t and t.get("bloqueo"):        # con ella se iría su bloqueo: la búsqueda abierta podría volver a pedirle
                raise ValueError("te ha bloqueado: se queda en la lista para que BuscaTron siga sin pedirle nada (tampoco desde "
                                 "la búsqueda abierta). Si ya te ha desbloqueado, reactívala con su chip")
            lista = [t for t in lista if t["host"] != c["borrar"]]
        if c.get("chip"):       # un solo chip, sobre la lista de ahora: una página abierta de antes no apaga las añadidas después
            otras = [t["host"] for t in lista if t.get("activa", True) and t["host"] != c["chip"]]
            c = {**c, "activas": otras + [c["chip"]] * bool(c.get("activa")), "reactivar": c["chip"] if c.get("activa") else ""}
        if "activas" in c:
            for t in lista:
                t["activa"] = t["host"] in c["activas"]
                if t.get("bloqueo") and c.get("reactivar") != t["host"]:
                    t["activa"], t["manual"] = False, True      # página abierta de antes del bloqueo: sigue sin recibir peticiones
                if t["activa"] and (bloqueo := t.pop("bloqueo", None)):     # la reactivas tú: deja de vigilarse como «te ha bloqueado»
                    t["manual"] = bool(bloqueo.get("manual", True))    # como la tenías; si no se sabe, solo enlace
                    t["suave_hasta"] = time.time() + programador.SUAVE_DIAS * 86400      # y vuelve con calma, como si volviera sola
        cfg.guarda(lista)
        return lista

    def log_message(self, *a):
        pass


class Servidor(ThreadingHTTPServer):
    # En Windows SO_REUSEADDR deja que dos procesos compartan puerto sin error.
    allow_reuse_address = os.name != "nt"
    daemon_threads = True

    def handle_error(self, request, client_address):
        if isinstance(sys.exc_info()[1], ConnectionError):      # el móvil cortó la conexión (pantalla bloqueada, otra app…)
            return
        super().handle_error(request, client_address)


def _ya_hay_uno(puerto):
    """True si en ese puerto ya responde otro BuscaTron (p. ej. el que arranca con Windows)."""
    try:
        with urllib.request.urlopen(f"http://127.0.0.1:{puerto}/api/arranque", timeout=2) as r:
            return "disponible" in json.load(r)
    except (OSError, ValueError):
        return False


def _abre_puerto(host, puerto):
    """Tras un reinicio desde la web, el BuscaTron anterior puede tardar un momento en soltar el puerto: se reintenta."""
    intentos = 40 if os.environ.pop("BUSCATRON_REINICIO", None) else 1
    for i in range(intentos):
        try:
            return Servidor((host, puerto), Handler)
        except OSError:
            if i == intentos - 1:
                raise
            time.sleep(0.5)


def sirve(puerto=8790, host="0.0.0.0", abrir=False, bandeja=False):
    try:
        servidor = _abre_puerto(host, puerto)
    except OSError as e:
        if abrir and _ya_hay_uno(puerto):          # ya está en marcha: basta con abrir su web
            print(f"BuscaTron ya está abierto en http://127.0.0.1:{puerto}; se abre en el navegador.")
            webbrowser.open(f"http://127.0.0.1:{puerto}")
            return
        raise SystemExit(f"No se pudo abrir el puerto {puerto} ({e.strerror}). "
                         f"¿Ya hay un BuscaTron abierto? Prueba otro: python -m buscatron --puerto {puerto + 1}")
    _servidor.update(host=host, puerto=puerto, obj=servidor)
    programador.arranca()
    telegram_bot.arranca()
    threading.Thread(target=motor.rellena_claves, daemon=True).start()
    local =f"http://127.0.0.1:{puerto}"
    print(f"BuscaTron en {local}  (Ctrl+C o cierra la ventana para parar)")
    if host not in ("127.0.0.1", "localhost"):
        for d in direcciones_red():
            print(f"  Desde el móvil ({d['tipo']}): http://{d['ip']}:{puerto}")
    if bandeja:
        from . import bandeja as icono
        print("Bandeja de Windows:", "icono activo" if icono.inicia(puerto) else "no disponible (la ventana sigue visible)")
    if abrir:
        threading.Timer(0.8, webbrowser.open, args=(local,)).start()
    try:
        servidor.serve_forever()
    except KeyboardInterrupt:
        pass
