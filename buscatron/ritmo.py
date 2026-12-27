"""Ritmo máximo por tienda: entre dos peticiones a la misma web pasan al menos INTERVALO segundos, vengan de una búsqueda,
de sus páginas siguientes o de las fichas. A una tienda que te ha bloqueado, ninguna. Las ráfagas son lo que hace que una web
bloquee tu conexión (Dungeon Marvels, 9/11/2026) o que su protección te marque como un programa (Cloudflare)."""
import threading
import time
from urllib.parse import urlparse

from . import tiendas

INTERVALO = 15
_cerrojo = threading.Lock()
_turno = {}           # host -> momento (time.monotonic) a partir del cual le toca la siguiente petición
_hecho = {}           # host -> momento (time.monotonic) de su última petición de verdad


def host(url):
    return tiendas.sin_www(urlparse(url).netloc.split(":")[0])


class SinLista(RuntimeError):
    """La lista de tiendas no se pudo leer en ese instante: no se pide nada (por si estuviera bloqueada), y no es culpa de la tienda."""


class Prohibida(ValueError):
    """Petición a una tienda que no se consulta: te ha bloqueado (hasta que la reactives), es «solo enlace» o de las que nunca
    se consultan (Bixoto…)."""


_bloqueadas = [None, frozenset()]      # (marca del archivo de tiendas, hosts bloqueados)


def _comprueba(h):
    import os
    try:
        st = os.stat(tiendas.RUTA)
        marca = (tiendas.RUTA, st.st_mtime_ns, st.st_size, tiendas.escrituras[0])
    except FileNotFoundError:
        marca = (tiendas.RUTA, None, None, tiendas.escrituras[0])
    except OSError:                     # en pleno cambio de archivo: nada de suponer que no hay bloqueadas
        marca = None
    if marca is None or marca != _bloqueadas[0]:
        try:
            lista = tiendas.lee_json(tiendas.RUTA) if marca is None or marca[1] is not None else []     # lee_json reintenta
        except OSError as e:             # si aun así falla, no se pide nada (y no es culpa de la tienda: no cuenta como caída)
            raise SinLista(f"no se pudo leer la lista de tiendas ({e})") from None
        _bloqueadas[:] = [marca, frozenset({host("https://" + t["host"]) for t in lista if t.get("bloqueo") or t.get("manual")}
                                           | {host("https://" + h) for h in tiendas.MANUALES})]     # Bixoto…: estén o no en tu lista
    if h in _bloqueadas[1] or any(h.endswith("." + b) for b in _bloqueadas[1]):      # también sus subdominios (m., tienda.…)
        raise Prohibida("esa tienda no se consulta (te bloqueó o es «solo enlace»): no se le hace ninguna petición")


def espera(url):
    """Espera su turno para pedir `url` y reserva el siguiente. Devuelve los segundos esperados."""
    h = host(url)
    if not h or h in ("127.0.0.1", "localhost"):
        return 0
    _comprueba(h)
    with _cerrojo:                      # se reserva el turno dentro del cerrojo y se espera fuera: varios hilos hacen cola
        ahora = time.monotonic()
        turno = max(ahora, _turno.get(h, 0))
        _turno[h] = turno + INTERVALO
    pausa = turno - ahora
    if pausa > 0:
        time.sleep(pausa)
        _comprueba(h)                   # pudo bloquearte mientras esperaba su turno
    return pausa


def comprueba_url(url):
    """Lanza Prohibida si la dirección es de una tienda que no se consulta (sin esperar turno)."""
    h = host(url)
    if h and h not in ("127.0.0.1", "localhost"):
        _comprueba(h)


def prohibidas():
    """Las webs a las que no se pide nada (te bloquearon, «solo enlace», Bixoto…), con la lista al día."""
    _comprueba("")
    return _bloqueadas[1]


def falta(url):
    """Segundos que faltan para que esa web tenga turno (0: ya)."""
    h = host(url)
    if not h or h in ("127.0.0.1", "localhost"):
        return 0
    with _cerrojo:
        return max(0.0, _falta(h, time.monotonic()))


def _falta(h, ahora):
    return _hecho.get(h, ahora - INTERVALO) + INTERVALO - ahora


def justo_antes(url):
    """Justo antes de hacer la petición: si la anterior a esa web fue hace menos de INTERVALO, espera lo que falte. El turno
    de espera() se reserva al pedir la página, pero en Chrome (uno solo, por orden) dos páginas de la misma tienda que
    esperaron en su cola podían abrirse seguidas: eso es una ráfaga."""
    h = host(url)
    if not h or h in ("127.0.0.1", "localhost"):
        return
    _comprueba(h)
    while True:
        with _cerrojo:
            ahora = time.monotonic()
            resto = _falta(h, ahora)
            if resto <= 0:
                _hecho[h] = ahora
                return
        time.sleep(resto)
        _comprueba(h)
