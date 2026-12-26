"""Se carga la primera: ninguna prueba toca los archivos reales (tiendas, ajustes, base de datos) ni sale a internet."""
import os
import socket
import tempfile
import unittest

from buscatron import ajustes, bd, tiendas

_d = tempfile.mkdtemp()
tiendas.RUTA, ajustes.RUTA, bd.RUTA = (os.path.join(_d, n) for n in ("tiendas.json", "config.json", "buscatron.db"))

# Ninguna conexión fuera de este ordenador mientras corren las pruebas: una prueba mal simulada no puede hacer una petición
# de verdad a una tienda (las ráfagas son lo que hace que te bloqueen)
_conecta, _resuelve = socket.socket.connect, socket.getaddrinfo


class SinRed(OSError):
    pass


def _solo_local(sock, direccion):
    host = direccion[0] if isinstance(direccion, tuple) else direccion
    if host not in ("127.0.0.1", "::1", "localhost"):
        raise SinRed(f"las pruebas no salen a internet ({host})")
    return _conecta(sock, direccion)


def _resuelve_local(host, *a, **k):
    if host not in ("127.0.0.1", "::1", "localhost", None):
        raise SinRed(f"las pruebas no salen a internet ({host})")
    return _resuelve(host, *a, **k)


socket.socket.connect, socket.getaddrinfo = _solo_local, _resuelve_local


class Aislamiento(unittest.TestCase):
    def test_sin_red(self):
        with self.assertRaises(OSError):
            socket.create_connection(("example.com", 80), timeout=1)

    def test_rutas_temporales(self):
        self.assertTrue(all(r.startswith(tempfile.gettempdir()) for r in (tiendas.RUTA, ajustes.RUTA, bd.RUTA)))
