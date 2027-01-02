"""Navegador opcional (Playwright + tu Chrome/Edge) para tiendas que cargan con JavaScript.

Si Playwright no está instalado, `disponible()` devuelve False y el resto de BuscaTron funciona igual.
Usa un perfil propio y persistente. Si una tienda pide una comprobación humana (captcha), no se intenta
saltarla: se lanza `Desafio` y, con `visible=True`, puedes resolverla tú en la ventana; la sesión queda guardada.
Todas las llamadas van por un único hilo propio, porque Playwright no admite varios hilos a la vez.
"""
import os
import queue
import re
import threading
import time

from . import ritmo, tiendas as cfg

PERFIL = os.path.join(cfg.RAIZ, "navegador_perfil")
RUTAS = [r"%ProgramFiles%\Google\Chrome\Application\chrome.exe",
         r"%ProgramFiles(x86)%\Google\Chrome\Application\chrome.exe",
         r"%LOCALAPPDATA%\Google\Chrome\Application\chrome.exe",
         r"%ProgramFiles(x86)%\Microsoft\Edge\Application\msedge.exe",
         r"%ProgramFiles%\Microsoft\Edge\Application\msedge.exe"]
DESAFIO = re.compile(r"captcha|verify you are human|just a moment|<title>\s*un momento|mientras se verifica su|attention required|are you a robot|"
                     r"comprobaci[oó]n de seguridad|no eres un robot|robot check|acceso denegado|access denied|verificaci[oó]n de seguridad|cloudflare", re.I)


RETO = re.compile(r"captcha|verify you are human|just a moment|<title>\s*un momento|mientras se verifica su|are you a robot|comprobaci[oó]n de seguridad|no eres un robot|"
                  r"robot check|verificaci[oó]n de seguridad|challenge", re.I)     # una comprobación que puedes resolver
RECHAZO = re.compile(r"access denied|acceso denegado|you have been blocked|has sido bloquead", re.I)


class Desafio(Exception):
    """La tienda pide una comprobación humana."""


class Cerrado(RuntimeError):
    """El Chrome al que se pidió la página se cerró antes de atenderla."""


def ejecutable():
    for r in RUTAS:
        p = os.path.expandvars(r)
        if os.path.exists(p):
            return p
    return None


def disponible():
    try:
        import playwright  # noqa: F401
    except ImportError:
        return False
    return ejecutable() is not None


def desafio(estado, html):
    """¿La página es una comprobación humana (captcha, «verificación de seguridad»…) y no la tienda?"""
    texto = re.sub(r"<script.*?</script>|<style.*?</style>", " ", html, flags=re.S | re.I)
    if estado in (401, 403, 429) and (RECHAZO.search(texto[:20000]) or not RETO.search(texto[:20000])):
        return False        # te rechaza («access denied», una página corta): es un rechazo y cuenta como tal, no un captcha
    return bool(estado in (202, 403, 429, 503) and (DESAFIO.search(texto) or len(texto) < 3000)
                or DESAFIO.search(texto[:6000]) and len(texto) < 20000)


def _contenido(pag):
    """pag.content() falla si justo se está recargando: se reintenta hasta que se estabiliza."""
    for _ in range(8):
        try:
            return pag.content()
        except Exception:
            pag.wait_for_timeout(1000)
    return pag.content()


def _patrones():
    """Lo que para el vigilante: todas las páginas (también cada salto de una redirección) y, de las webs que no se
    consultan, cualquier cosa (imágenes, scripts, precargas…). Nada más pasa por él: la caché de Chrome sigue."""
    p = [{"urlPattern": "*", "resourceType": "Document", "requestStage": "Request"}]
    try:
        hs = ritmo.prohibidas()
    except Exception:               # noqa: BLE001  (lista ilegible: las páginas siguen vigiladas)
        hs = ()
    for h in sorted(hs):
        p += [{"urlPattern": f"*://{h}/*", "requestStage": "Request"}, {"urlPattern": f"*://*.{h}/*", "requestStage": "Request"}]
    return p


def _vigila(ctx, pag):
    """Cada documento que la pestaña va a pedir (la página, cada salto de una redirección, una recarga, un iframe) pasa por
    aquí ANTES de salir: a una tienda que no se consulta (te bloqueó, «solo enlace», Bixoto…) no se le pide nada. Solo los
    documentos: imágenes, estilos y scripts no se tocan y Chrome conserva su caché (ctx.route, de Playwright, la quitaba)."""
    s = ctx.new_cdp_session(pag)

    def pausada(ev):
        try:
            ritmo.comprueba_url(ev["request"]["url"])
            sigue = True
        except Exception:           # noqa: BLE001  (también si la lista no se puede leer: nada)
            sigue = False
        try:
            if sigue:
                s.send("Fetch.continueRequest", {"requestId": ev["requestId"]})
            else:
                s.send("Fetch.failRequest", {"requestId": ev["requestId"], "errorReason": "BlockedByClient"})
        except Exception:           # noqa: BLE001  (la pestaña ya no existe)
            pass
    s.on("Fetch.requestPaused", pausada)
    s.send("Fetch.enable", {"patterns": _patrones()})
    return s


def _pestana(ctx, pag=None):
    """(pestaña, su vigilante)."""
    pag = pag or ctx.new_page()
    try:
        return pag, _vigila(ctx, pag)
    except Exception as e:          # noqa: BLE001  (sin vigilante queda la comprobación de adónde acabó cada página)
        print(f"Chrome: no se pudo vigilar sus navegaciones ({str(e)[:80]})")
        return pag, None


OCIOSO = 15 * 60       # segundos sin páginas tras los que se cierra Chrome (se abre solo cuando vuelve a hacer falta)


class _Hilo(threading.Thread):
    def __init__(self, visible):
        super().__init__(daemon=True, name="navegador")
        self.visible, self.cola, self.listo, self.error = visible, queue.Queue(), threading.Event(), None
        self.a_proposito = False         # se cierra para cambiar de ventana: lo que quede en su cola va al Chrome nuevo

    def run(self):
        try:
            from playwright.sync_api import sync_playwright
            with sync_playwright() as pw:
                for intento in range(4):
                    # El Chrome anterior (al pasar de invisible a visible) puede tardar unos segundos en soltar el perfil.
                    try:
                        ctx = pw.chromium.launch_persistent_context(
                            PERFIL, executable_path=ejecutable(), headless=not self.visible, locale="es-ES",
                            viewport={"width": 1280, "height": 900})
                        break
                    except Exception:
                        if intento == 3:
                            raise
                        time.sleep(4)
                pag, sesion = _pestana(ctx, ctx.pages[0] if ctx.pages else None)
                self.listo.set()
                while True:
                    try:
                        url, sal, espera, empieza = self.cola.get(timeout=OCIOSO)
                    except queue.Empty:             # sin nada que leer desde hace rato: su memoria (~700 MB) hace falta para otras cosas
                        self.a_proposito = True     # lo que llegue justo ahora va a un Chrome nuevo
                        break
                    if url is None:
                        break
                    if getattr(empieza, "cancelada", False):
                        continue            # quien la pidió ya se cansó de esperar: abrirla ahora sería una petición fuera de ritmo
                    if ritmo.falta(url) > 0:        # su tienda aún no tiene turno: antes, la primera de otra que ya lo tenga
                        with self.cola.mutex:       # (la cola, cogida: otros hilos están metiendo páginas)
                            q = self.cola.queue
                            for j, otro in enumerate(q):
                                if otro[0] is None:
                                    break           # lo de detrás del cierre no se adelanta
                                if not getattr(otro[3], "cancelada", False) and ritmo.falta(otro[0]) == 0:
                                    del q[j]
                                    q.appendleft((url, sal, espera, empieza))     # la suya, la primera para después
                                    url, sal, espera, empieza = otro
                                    break
                    with _cancela:
                        if getattr(empieza, "cancelada", False):
                            continue
                        empieza.set()
                    try:
                        if sesion is not None:      # las webs que no se consultan, al día (una puede haberte bloqueado ahora)
                            try:
                                sesion.send("Fetch.enable", {"patterns": _patrones()})
                            except Exception:       # noqa: BLE001
                                pass
                        ritmo.justo_antes(url)      # el turno, al abrirla de verdad (no al entrar en la cola)
                        resp = pag.goto(url, wait_until="domcontentloaded", timeout=45000)
                        # ¿acabó en una tienda que no se consulta (te bloqueó, «solo enlace», Bixoto…) por una redirección?
                        # No se sigue leyendo (ni se espera a que cargue lo demás)
                        ritmo.comprueba_url(pag.url)
                        try:
                            pag.wait_for_load_state("networkidle", timeout=12000)
                        except Exception:
                            pass
                        pag.wait_for_timeout(1200)
                        estado, contenido = (resp.status if resp else 200), _contenido(pag)
                        # Pantallas de carga que se recargan solas (meta refresh): se espera como haría un visitante.
                        for _ in range(5):
                            if len(contenido) < 4000 and re.search(r"http-equiv=.?refresh", contenido, re.I):
                                pag.wait_for_timeout(3500)
                                try:
                                    pag.wait_for_load_state("networkidle", timeout=8000)
                                except Exception:
                                    pass
                                contenido, estado = _contenido(pag), 200
                            else:
                                break
                        if espera and self.visible and desafio(estado, contenido):
                            fin = time.time() + espera
                            while time.time() < fin:            # sin recargar: la persona resuelve la comprobación en la ventana
                                pag.wait_for_timeout(2000)
                                contenido = _contenido(pag)
                                if not desafio(200, contenido):
                                    estado = 200
                                    try:
                                        pag.wait_for_load_state("networkidle", timeout=8000)
                                    except Exception:
                                        pass
                                    contenido = _contenido(pag)
                                    break
                        ritmo.comprueba_url(pag.url)      # también tras una recarga de su pantalla de carga
                        sal.put((estado, contenido))
                    except Exception as e:
                        if "ERR_BLOCKED_BY_CLIENT" in str(e):      # el vigilante paró la petición a una tienda que no se consulta
                            e = ritmo.Prohibida("lleva a una tienda que BuscaTron no consulta")
                        sal.put(e)
                        # Una página pesada puede colgar la pestaña («Page crashed»): sin abrir otra, todas las tiendas
                        # siguientes fallaban con la pestaña muerta.
                        if re.search(r"crash|closed", str(e), re.I):
                            try:
                                pag.close()
                            except Exception:
                                pass
                            pag, sesion = _pestana(ctx)
                    try:                        # la tienda no se queda abierta (su JavaScript seguiría pidiendo cosas horas)
                        pag.goto("about:blank", timeout=5000)
                    except Exception:           # noqa: BLE001
                        pass
                ctx.close()
        except Exception as e:
            self.error = e
            self.listo.set()
        finally:                                # lo que quedaba en la cola se entera ya (no espera 15 min a un Chrome muerto)
            while True:
                try:
                    url, sal, _, empieza = self.cola.get_nowait()
                except queue.Empty:
                    break
                if sal is not None:
                    empieza.set()
                    sal.put(Cerrado("el navegador se ha cerrado"))


_hilo = None
_cerrojo = threading.Lock()
_cancela = threading.Lock()   # empezar una página o cancelarla, de una en una
EN_COLA = 900          # lo más que una página espera su turno en Chrome (s)


def cierra(espera=0):
    """Cierra Chrome. Con `espera`, aguarda hasta esos segundos a que suelte su perfil (al reiniciar BuscaTron)."""
    global _hilo
    with _cerrojo:
        h = _hilo
        if h and h.is_alive():
            h.cola.put((None, None, 0, None))
        _hilo = None
    if espera and h:
        h.join(espera)


def cierra_ventana():
    """Cierra la ventana de Chrome abierta para que resolvieras captchas, cuando acaba lo que tiene en cola: lo que venga
    después (revisiones, fichas) vuelve a ir sin ventana, en vez de cargar tiendas en tu pantalla."""
    global _hilo
    with _cerrojo:
        if _hilo is not None and _hilo.is_alive() and _hilo.visible:
            _hilo.a_proposito = True
            _hilo.cola.put((None, None, 0, None))
            _hilo.join(EN_COLA)
            _hilo = None


def get(url, visible=False, timeout=120, esperar_humano=0, otra_vez=True):
    """Como fetch.get pero renderizando la página. Lanza Desafio si pide comprobación humana.
    Con visible=True y esperar_humano>0 (segundos) da tiempo a que la resuelvas tú en la ventana. visible=None: con el Chrome
    que haya abierto (una ficha no cierra la ventana en la que estás resolviendo un captcha)."""
    global _hilo
    pedido = visible
    ritmo.espera(url)
    with _cerrojo:
        if visible is None:
            visible = bool(_hilo is not None and _hilo.is_alive() and _hilo.visible)
        if _hilo is not None and _hilo.is_alive() and _hilo.visible != visible:
            # Se cierra cuando acabe lo que ya tiene en cola (la cola va en orden): cortarlo dejaba páginas a medias
            # («Target page… closed») y el perfil ocupado para el Chrome nuevo («no se pudo abrir el navegador»).
            _hilo.a_proposito = True
            _hilo.cola.put((None, None, 0, None))
            _hilo.join(EN_COLA)
            _hilo = None
        if _hilo is None or not _hilo.is_alive():
            _hilo = _Hilo(visible)
            _hilo.start()
        h = _hilo
    h.listo.wait(30)
    if h.error:
        raise RuntimeError(f"no se pudo abrir el navegador: {str(h.error)[:100]}")
    espera = esperar_humano if visible else 0
    sal, empieza = queue.Queue(), threading.Event()
    h.cola.put((url, sal, espera, empieza))
    # Hay un solo Chrome y atiende las páginas de una en una: el tiempo límite cuenta desde que empieza con ESTA página,
    # no desde que entró en la cola (con muchas tiendas, las últimas caducaban sin haberse consultado).
    fin = time.time() + EN_COLA
    while not empieza.wait(1):
        if time.time() > fin or not h.is_alive():
            with _cancela:
                if empieza.is_set():
                    break                   # Chrome acaba de empezar con ella: se espera su resultado
                empieza.cancelada = True
            if not h.is_alive() and h.a_proposito and otra_vez:     # se cerró para cambiar de ventana: al Chrome nuevo
                return get(url, pedido, timeout, esperar_humano, otra_vez=False)
            raise TimeoutError("el navegador tenía demasiadas páginas pendientes" if h.is_alive() else "el navegador se ha cerrado") from None
    try:
        r = sal.get(timeout=timeout + espera)
    except queue.Empty:
        raise TimeoutError("el navegador no respondió a tiempo") from None
    if isinstance(r, Cerrado) and h.a_proposito and otra_vez:
        return get(url, pedido, timeout, esperar_humano, otra_vez=False)
    if isinstance(r, Exception):
        raise r
    estado, html = r
    if desafio(estado, html):
        raise Desafio("la tienda pide una comprobación humana")
    return estado, html
