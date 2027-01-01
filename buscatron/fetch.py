"""Descarga de páginas con la biblioteca estándar."""
import gzip
import re
import string
import threading
import urllib.parse
import urllib.request
import urllib.error

from . import ritmo

UA = ("Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
      "(KHTML, like Gecko) Chrome/124.0 Safari/537.36")


class _Redirige(urllib.request.HTTPRedirectHandler):
    """Una redirección es otra petición: también espera su turno, y nunca va a una tienda que no se consulta."""

    def redirect_request(self, req, fp, code, msg, headers, newurl):
        ritmo.espera(newurl)
        ritmo.justo_antes(newurl)
        return super().redirect_request(req, fp, code, msg, headers, newurl)


_ABRIDOR = urllib.request.build_opener(_Redirige)
_hilo = threading.local()       # la última petición de este hilo y dónde acabó


def acabo_en(url):
    """Dirección final de la última petición de este hilo, si fue a `url` y hubo redirección; None si no."""
    url, (pedida, final) = _escapa(url), getattr(_hilo, "ultima", (None, None))
    return final if pedida == url and final != url else None


def _escapa(url):
    """La dirección con sus acentos y espacios codificados: sin esto, Python no llega a pedirla."""
    return urllib.parse.quote(url, safe=string.punctuation)


def _abre(req, timeout):
    """Abre la petición con el abridor que respeta el ritmo en las redirecciones (las pruebas lo sustituyen aquí)."""
    return _ABRIDOR.open(req, timeout=timeout)


def get(url, timeout=25):
    """Devuelve (estado, texto). Lanza URLError si la red falla. Respeta el ritmo máximo de cada web (ritmo.py), también en
    las redirecciones."""
    url = _escapa(url)
    ritmo.espera(url)
    ritmo.justo_antes(url)
    req = urllib.request.Request(url, headers={
        "User-Agent": UA,
        "Accept": "text/html,application/xhtml+xml",
        "Accept-Language": "es-ES,es;q=0.9",
        "Accept-Encoding": "gzip",
    })
    try:
        with _abre(req, timeout=timeout) as r:
            data = r.read()
            _hilo.ultima = (url, getattr(r, "url", None) or url)
            if r.headers.get("Content-Encoding") == "gzip":
                data = gzip.decompress(data)
            return r.status, decodifica(data, r.headers.get_content_charset())
    except urllib.error.HTTPError as e:
        return e.code, ""


def decodifica(data, charset=None):
    """UTF-8 estricto primero; si falla, el charset declarado o cp1252."""
    try:
        return data.decode("utf-8")
    except UnicodeDecodeError:
        pass
    m = re.search(rb"charset=[\"']?([A-Za-z0-9_-]+)", data[:4096])
    for c in (charset, m.group(1).decode() if m else None, "cp1252"):
        if c:
            try:
                return data.decode(c)
            except (LookupError, UnicodeDecodeError):
                continue
    return data.decode("utf-8", "replace")
