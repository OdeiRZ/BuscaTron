"""v0.25.74: lo que salió de la segunda revisión completa de la app del 1/1/2027."""
import json
import os
import tempfile
import unittest
from unittest import mock

from buscatron import ajustes, bd, extract, historico, importar, motor, tiendas, web

TARJETA = '<a href="/p/1"><img></a><div><p>{}</p><span>{}</span></div>'


def shopify(*productos):
    return json.dumps({"resources": {"results": {"products": [
        {"available": stock, "price": precio, "title": titulo, "url": f"/products/{n}?_pos={n}&_psq=x&_ss=e&_v=1.0"}
        for n, (titulo, precio, stock) in enumerate(productos)]}}})


class Direcciones(unittest.TestCase):
    def test_como_llegaste_a_la_ficha_no_es_la_ficha(self):
        for cola in ("?_pos=3&_sid=a1b2&_ss=r", "?queryID=ab12&objectID=5&indexName=p", "?search_query=catan&results=12", "?_psq=cat&_ss=e&_psid=9"):
            self.assertEqual(extract.limpia_url("https://t.es/p/catan" + cola), "https://t.es/p/catan")
        self.assertEqual(extract.limpia_url("https://t.es/p/catan?variant=5&_pos=1"), "https://t.es/p/catan?variant=5")
        self.assertEqual(extract.limpia_url("https://t.es/index.php?id_product=7&results=3"), "https://t.es/index.php?id_product=7")

    def test_la_pagina_siguiente_conserva_la_busqueda(self):
        h = '<link rel="next" href="/buscar?search_query=catan&p=2"><a href="/p/1">Catan</a> 20 €'
        self.assertEqual(extract.analiza(h, "https://t.es/buscar?search_query=catan", "catan")[1], "https://t.es/buscar?search_query=catan&p=2")

    def test_titulo_sacado_de_la_direccion(self):
        for u, t in (("catan-expansion-id-040010799", "catan expansion"), ("catan-junior-123", "catan junior"), ("12-catan", "catan")):
            self.assertEqual(extract.titulo_desde_url("https://t.es/" + u).lower(), t)

    def test_anadir_tienda_con_parametros(self):
        for e in ("https://t.es?utm_source=x", "t.es/#inicio", "http://t.es/juegos?x=1", "t.es"):
            self.assertEqual(web.analiza_direccion(e)[0], "t.es")


class EnlacesSinTexto(unittest.TestCase):
    def lee(self, h, q="catan"):
        return [(x["titulo"], x["precio"]) for x in extract.extrae(h, "https://t.es/?s=x", q)]

    def test_el_nombre_va_suelto_detras(self):
        h = TARJETA.format("Catan Junior", "20,00 €") + TARJETA.replace("/1", "/2").format("Catan Plus", "30,00 €")
        self.assertEqual(self.lee(h), [("Catan Junior", 20), ("Catan Plus", 30)])

    def test_no_se_inventa_productos(self):
        for h in ('<a href="/p/1"><img></a><p>Catan Junior</p>',                                               # sin precio
                  '<a href="/c/1"><img></a><p>Catan Junior</p><a href="/p/2">Otro juego</a><span>20,00 €</span>',     # el precio es del siguiente
                  TARJETA.format("Dixit", "20,00 €")):                                                                # no es lo que buscas
            self.assertEqual(self.lee(h), [], h)
        h = '<a href="/p/1"><img></a><p>Catan en oferta</p><span>20,00 €</span><a href="/p/1">Catan Junior</a><span>20,00 €</span>'
        self.assertEqual(self.lee(h), [("Catan Junior", 20)])                                                         # su otro enlace sí lleva el nombre


class NombreDeLaFoto(unittest.TestCase):
    def lee(self, alt, titulo, texto, q="catan"):
        h = f'<a href="/p/1?results=2" title="{titulo}"><img alt="{alt}"></a><span>20,00 €</span><a href="/p/1">{texto}</a>'
        return [(x["titulo"], x["precio"]) for x in extract.extrae(h, "https://t.es/?s=x", q)]

    def test_manda_el_que_se_lee(self):
        self.assertEqual(self.lee("Catan Junior", "Catan Plus", "Catan Plus"), [("Catan Plus", 20)])
        self.assertEqual(self.lee("Catan Junior", "Dixit", "Dixit"), [])                  # la foto engaña: no es lo que buscas
        self.assertEqual(self.lee("Dixit", "Catan", "Catan"), [("Catan", 20)])

    def test_sin_esa_confirmacion_se_queda_el_de_la_foto(self):
        self.assertEqual(self.lee("Catan Junior", "Ver producto", "Comprar"), [("Catan Junior", 20)])
        self.assertEqual(self.lee("Catan Junior", "", "Más"), [("Catan Junior", 20)])
        self.assertEqual(self.lee("Catan Junior", "Catan Plus", "Más"), [("Catan Junior", 20)])


class Shopify(unittest.TestCase):
    BUSCA = "https://t.es/search?q=catan"
    PAGINA = '<script src="/cdn/shop/x.js"></script><a href="/products/catan?_pos=1">Catan</a>'
    LISTA = "https://t.es/search/suggest.json?q=catan&resources%5Btype%5D=product&resources%5Blimit%5D=10"

    def test_cuando_hace_falta(self):
        nueva = extract.sugerencias_shopify(self.PAGINA, self.BUSCA, "catan")
        self.assertEqual(tiendas.url_busqueda(nueva, "catan"), self.LISTA)
        for h, u in ((self.PAGINA.replace("/cdn/shop/", "/"), self.BUSCA),                # no es Shopify
                     (self.PAGINA, "https://t.es/collections/all"),                       # no es su buscador
                     (self.PAGINA.replace(">Catan<", ">Dixit<"), self.BUSCA)):            # no encuentra lo que buscas
            self.assertIsNone(extract.sugerencias_shopify(h, u, "catan"))

    def test_se_lee_con_precio_y_existencias(self):
        j = shopify(("Catan", "39.95", True), ("Catan Junior", "20.00", False), ("Dixit", "25.00", True), ("Catan gratis", "0.00", True))
        for h in (j, "<html><head></head><body><pre>" + j.replace("&", "&amp;") + "</pre></body></html>"):       # directa y con Chrome
            r, sig = extract.analiza(h, self.LISTA, "catan")
            self.assertEqual([(x["titulo"], x["precio"], x["agotado"], x["url"]) for x in r][:2],
                             [("Catan", 39.95, False, "https://t.es/products/0"), ("Catan Junior", 20, True, "https://t.es/products/1")])
            self.assertNotIn("Dixit", [x["titulo"] for x in r])
            self.assertIsNone(sig)
        for h in ("", "{}", "<html>Error</html>", '{"resources": null}'):
            self.assertEqual(extract.analiza(h, self.LISTA, "catan"), ([], None))

    def _intenta(self, lista):
        t, pedidas = {"host": "t.es", "plantilla": "https://t.es/search?q={q}"}, []

        def get(u):
            pedidas.append(u)
            return 200, self.PAGINA if u == self.BUSCA else lista
        motor._hilo_rechazo.cortado = False
        with mock.patch.object(motor.time, "sleep"):
            r, err = motor._intenta(t, "catan", get)
        return t, pedidas, r, err

    def test_la_tienda_lo_aprende(self):
        t, pedidas, r, err = self._intenta(shopify(("Catan", "39.95", True)))
        self.assertEqual((pedidas, len(r), err), ([self.BUSCA, self.LISTA], 1, None))
        self.assertTrue(t["plantilla"].startswith("https://t.es/search/suggest.json?q={q}"))
        self.assertFalse(motor._hilo_rechazo.cortado)

    def test_una_lista_llena_puede_dejarse_productos(self):
        self._intenta(shopify(*[(f"Catan {n}", "20.00", True) for n in range(10)]))
        self.assertTrue(motor._hilo_rechazo.cortado)

    def test_los_enlaces_abren_una_pagina(self):
        t = {"host": "t.es", "plantilla": "https://t.es/search/suggest.json?q={q}"}
        self.assertEqual(tiendas.enlace_busqueda(t["plantilla"], "catan junior"), "https://t.es/search?q=catan+junior")
        self.assertEqual(tiendas.enlace_busqueda("https://t.es/?s={q}", "catan"), "https://t.es/?s=catan")
        self.assertIn(".replace('/search/suggest.json','/search')", web._pagina())


class SegundaManoEnTiendaNormal(unittest.TestCase):
    def setUp(self):
        self.d = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
        for m, a, f in ((bd, "RUTA", "b.db"), (ajustes, "RUTA", "c.json"), (tiendas, "RUTA", "t.json")):
            p = mock.patch.object(m, a, os.path.join(self.d.name, f))
            p.start()
            self.addCleanup(p.stop)
        self.addCleanup(self.d.cleanup)
        tiendas.guarda([{"host": "a.es", "activa": True, "plantilla": "https://a.es/?s={q}"}])

    def test_solo_si_la_pides(self):
        da = [{"titulo": n, "url": "https://a.es/" + str(i), "precio": p, "agotado": False, "preventa": False, "estado": ""}
              for i, (n, p) in enumerate((("Catan", 40), ("Catan (Segunda Mano)", 15), ("Catan Junior 2ª mano", 10)))]
        with mock.patch.object(motor, "_tienda", lambda t, *a, **k: (t["host"], [dict(x) for x in da], None)):
            self.assertEqual([x["titulo"] for x in motor.buscar("catan")[0]], ["Catan"])
            todos = motor.buscar("catan", segunda_mano=True)[0]
        self.assertEqual({x["titulo"]: x["origen"] for x in todos},
                         {"Catan": "tienda", "Catan (Segunda Mano)": "segunda_mano", "Catan Junior 2ª mano": "segunda_mano"})


class Textos(unittest.TestCase):
    def test_hace(self):
        self.assertEqual([historico.hace(n) for n in (0, 1, 2, 44)], ["hoy", "ayer", "hace 2 días", "hace 44 días"])


if __name__ == "__main__":
    unittest.main()
