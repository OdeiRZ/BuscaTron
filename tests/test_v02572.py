"""v0.25.72: lo que salió de la revisión completa de la app del 1/1/2027."""
import os
import socket
import tempfile
import time
import unittest
import urllib.error
from unittest import mock

from buscatron import abierta, ajustes, bd, descubre, extract, fetch, importar, motor, seguimiento, telegram_bot, tiendas, web


class LectorDePaginas(unittest.TestCase):
    def lee(self, h, q="catan"):
        return [(x["titulo"], x["precio"], x["agotado"], x["preventa"]) for x in extract.extrae(h, "https://t.es/?s=x", q)]

    def precio(self, h):
        return [x[1] for x in self.lee('<a href="/p/1">Catan</a>' + h)]

    def test_un_enlace_roto_no_estropea_la_pagina(self):
        h = '<a href="http://[contacto">Escríbenos</a><link rel="next" href="http://[x"><a href="/p/1">Catan</a> 20,00 €'
        self.assertEqual(self.lee(h), [("Catan", 20.0, False, False)])

    def test_centimos_en_otro_elemento(self):
        for h in ("29<sup>99</sup> €", "29<sup>,99 €</sup>", "<span>29</span><span class='cents'>99</span><span>€</span>", "29,<sup>99</sup>€", "29<sup>99 €</sup>"):
            self.assertEqual(self.precio(h), [29.99], h)
        self.assertEqual(self.precio("<b>2</b> <b>20 €</b>"), [20])            # «2» jugadores y su precio: no son céntimos
        self.assertEqual(self.precio("<b>2</b><b>1299</b> €"), [1299])
        self.assertEqual(self.precio("<b>1</b><span class='text-center'>20 €</span>"), [20])      # «center» no es «cent»
        self.assertEqual(self.precio("<b>1.</b><span>20 €</span>"), [20])                         # «1.» de una lista numerada

    def test_numero_y_euro_separados(self):
        for h, p in (("<b>29.99</b> €", 29.99), ("<b>1.299,00</b> €", 1299), ("<b>12,6</b> €", 12.6), ("<b>1.299</b> €", 1299)):
            self.assertEqual(self.precio(h), [p], h)

    def test_precio_regular(self):
        self.assertEqual(self.precio('<span class="regular-price">54,99 €</span>'), [54.99])                        # el único que hay
        self.assertEqual(self.precio('<span class="regular-price">54,99 €</span><span class="price">40,00 €</span>'), [40])
        self.assertEqual(self.precio('<span class="price">40,00 €</span><span class="regular-price">54,99 €</span>'), [40])
        self.assertEqual(self.precio('<del><span class="regular-price">54,99 €</span></del>'), [])                   # tachado de verdad
        r = '<span class="regular-price">54,99 €</span><a href="/p/1">Catan</a>'                                     # entre la foto y el título
        self.assertEqual(self.precio(r + '<span class="price">40,00 €</span>'), [40])
        self.assertEqual(self.precio(r), [54.99])

    def test_un_cierre_suelto_no_destacha(self):
        self.assertEqual(self.precio("<del>50,00 €</p> 45,00 €</del> 30,00 €"), [30])

    def test_el_pie_de_la_pagina_no_es_del_ultimo_producto(self):
        h = '<html><body><div><a href="/p/1">Catan</a> 20,00 €</div><footer><a href="/c/pre">Preventas</a> <span>Ocultar agotados</span></footer></body></html>'
        self.assertEqual(self.lee(h), [("Catan", 20.0, False, False)])
        for h in ('<article><a href="/p/1">Catan</a> 20,00 € <footer>Agotado</footer></article>',            # el pie de su tarjeta sí es suyo
                  '<div><a href="/p/1">Catan</a><footer>20,00 € Agotado</footer></div><footer>Preventa</footer>'):
            self.assertEqual(self.lee("<body>" + h + "</body>"), [("Catan", 20.0, True, False)], h)

    def test_ficha_con_variantes(self):
        o = lambda p, d: '{"@type":"Offer","price":"%s","availability":"https://schema.org/%s"}' % (p, d)            # noqa: E731
        f = lambda *os_: extract.datos_producto('<script type="application/ld+json">{"@type":"Product","name":"Catan","offers":[%s]}</script>' % ",".join(os_))  # noqa: E731
        self.assertEqual([f(o(30, "OutOfStock"), o(35, "InStock"))[k] for k in ("precio", "agotado")], [35, False])
        self.assertEqual([f(o(30, "OutOfStock"), o(35, "SoldOut"))[k] for k in ("precio", "agotado")], [30, True])
        self.assertEqual([f(o(30, "InStock"), o(25, "InStock"))[k] for k in ("precio", "agotado")], [30, False])     # como siempre: la primera

    def test_pegado_sin_el_agotado_del_siguiente(self):
        r = importar.parsea("Catan Junior\n20,00 €\nAñadir al carrito\nMonopoly\n15,00 €\nAgotado", "catan")
        self.assertEqual([(x["precio"], x["agotado"]) for x in r], [(20.0, False)])
        self.assertTrue(importar.parsea("Catan Junior\n20,00 €\nAgotado\nMonopoly\n15,00 €", "catan")[0]["agotado"])


class Peticiones(unittest.TestCase):
    def test_direccion_con_acentos_y_espacios(self):
        pedidas = []

        class R:
            status, url, headers = 200, None, mock.Mock(get=lambda k: None, get_content_charset=lambda: None)
            __enter__ = lambda s: s                 # noqa: E731
            __exit__ = lambda s, *a: False          # noqa: E731
            read = lambda s: b"ok"                  # noqa: E731
        with mock.patch.object(fetch, "_abre", lambda req, timeout: (pedidas.append(req.full_url), R())[1]), \
             mock.patch.object(fetch.ritmo, "espera"), mock.patch.object(fetch.ritmo, "justo_antes"):
            self.assertEqual(fetch.get("https://t.es/rol clásico/?s=a%20b&x=[1]"), (200, "ok"))
        self.assertEqual(pedidas, ["https://t.es/rol%20cl%C3%A1sico/?s=a%20b&x=[1]"])
        self.assertIsNone(fetch.acabo_en("https://t.es/rol clásico/?s=a%20b&x=[1]"))       # no es una redirección

    def test_el_buscador_de_otra_web_no_es_el_de_la_tienda(self):
        f = '<form action="%s"><input name="q"></form>'
        self.assertIsNone(descubre.plantilla(f % "https://www.google.com/search", "https://www.t.es/"))
        self.assertEqual(descubre.plantilla(f % "https://tienda.t.es/b", "https://www.t.es/"), "https://tienda.t.es/b?q={q}")


class ConDatos(unittest.TestCase):
    def setUp(self):
        d = tempfile.mkdtemp()
        for m, n in ((bd, "t.db"), (ajustes, "c.json"), (tiendas, "l.json")):
            p = mock.patch.object(m, "RUTA", os.path.join(d, n))
            p.start()
            self.addCleanup(p.stop)
        motor._alias_leido[0] = None
        self.addCleanup(motor._alias_leido.__setitem__, 0, None)

    # --- conexión
    def _falla(self, e, resuelve):
        with mock.patch.object(motor, "_tienda_viva", side_effect=e), mock.patch.object(motor.socket, "getaddrinfo", resuelve):
            err = motor._tienda_base({"host": "t.es"}, "x")[2]
        self.assertTrue(motor.es_caida(err))                       # la búsqueda lo cuenta como fallo siempre
        return motor.caida_hasta("t.es") > 0

    def test_sin_internet_en_casa_las_tiendas_no_esperan(self):
        sin_nombre = urllib.error.URLError(socket.gaierror(11001, "getaddrinfo failed"))
        self.assertFalse(self._falla(sin_nombre, mock.Mock(side_effect=socket.gaierror(11001, "x"))))
        self.assertTrue(self._falla(sin_nombre, mock.Mock(return_value=[1])))                 # internet va: es la tienda

    def test_una_tienda_que_corta_la_conexion_a_chrome_tambien_espera(self):
        self.assertFalse(self._falla(RuntimeError("Page.goto: net::ERR_INTERNET_DISCONNECTED at https://t.es"), mock.Mock()))
        self.assertTrue(self._falla(RuntimeError("Page.goto: net::ERR_CONNECTION_RESET at https://t.es"), mock.Mock()))

    def test_captcha_en_la_busqueda_de_repaso(self):
        with mock.patch.object(motor.time, "sleep"), mock.patch.object(motor.fetch, "get", side_effect=motor.navegador.Desafio("x")):
            self.assertIsNone(motor._repaso({"host": "t.es"}, "https://t.es/?q={q}", "x", None))
        self.assertIn("t.es", motor._captchas())

    def test_el_aviso_legal_de_recaptcha_no_es_un_captcha(self):
        t = {"host": "t.es", "plantilla": "https://t.es/?s={q}"}
        pie = "<body>No hay resultados. Este sitio está protegido por reCAPTCHA y se aplican las condiciones de Google</body>"
        self.assertEqual(motor._intenta(t, "catan", lambda u: (200, pie)), ([], motor.SIN_COINCIDENCIAS))
        with self.assertRaises(motor.navegador.Desafio):
            motor._intenta(t, "catan", lambda u: (200, "<body>Introduce el captcha para continuar</body>"))

    def test_lo_aprendido_no_pisa_la_direccion_que_cambiaste_mientras(self):
        tiendas.guarda([{"host": "a.es", "plantilla": "mia"}, {"host": "b.es", "plantilla": None}])
        tiendas.aplica_descubiertas({"a.es": ("aprendida", False, "vieja"), "b.es": ("aprendida", True, None)})
        r = {t["host"]: t for t in tiendas.carga()}
        self.assertEqual((r["a.es"]["plantilla"], r["b.es"]["plantilla"], r["b.es"]["js"]), ("mia", "aprendida", True))

    def test_una_web_rara_no_tira_la_busqueda_abierta(self):
        with mock.patch.object(abierta.fetch, "get", return_value=(200, "<a>")), mock.patch.object(abierta.extract, "extrae", side_effect=ValueError("x")):
            self.assertEqual(abierta._lee_pagina("https://t.es/x", "catan"), (None, []))
        h = '<script type="application/ld+json">{"@type":"Product","name":"Catan","url":"/p/1","offers":{"price":"20"}}</script>'
        with mock.patch.object(abierta.fetch, "get", return_value=(200, h)):
            self.assertEqual(abierta._lee_pagina("https://t.es/x", "catan")[1][0]["url"], "https://t.es/p/1")

    # --- tiendas y búsquedas
    def _cambia(self, **c):
        return {t["host"]: t for t in web.Handler._cambia_tiendas(None, c)}

    def test_no_consultarla_al_anadir(self):
        tiendas.guarda([{"host": "www.a.es", "activa": True, "manual": True, "plantilla": "https://www.a.es/?s={q}"}])
        self.assertTrue(self._cambia(anadir="nueva.es", manual=True)["nueva.es"]["manual"])
        self.assertFalse(self._cambia(anadir="otra.es", manual=False)["otra.es"].get("manual"))
        self.assertTrue(self._cambia(anadir="https://www.a.es/buscar?q={q}", manual=False)["www.a.es"]["manual"])      # sigue sin consultarse

    def test_un_chip_desde_una_pagina_de_antes(self):
        tiendas.guarda([{"host": h, "activa": a} for h, a in (("a.es", True), ("b.es", False), ("nueva.es", True))])
        act = lambda r: sorted(h for h, t in r.items() if t["activa"] and h in ("a.es", "b.es", "nueva.es"))           # noqa: E731
        self.assertEqual(act(self._cambia(chip="b.es", activa=True)), ["a.es", "b.es", "nueva.es"])
        self.assertEqual(act(self._cambia(chip="a.es", activa=False)), ["b.es", "nueva.es"])

    def test_reactivar_una_bloqueada_con_su_chip(self):
        tiendas.guarda([{"host": "a.es", "activa": False, "manual": True, "bloqueo": {"desde": 1, "manual": False}}, {"host": "b.es", "activa": True}])
        r = self._cambia(chip="b.es", activa=False)
        self.assertTrue(r["a.es"]["bloqueo"] and not r["a.es"]["activa"])                 # otro chip no la toca
        r = self._cambia(chip="a.es", activa=True)
        self.assertEqual((r["a.es"]["activa"], r["a.es"]["manual"], "bloqueo" in r["a.es"]), (True, False, False))

    def test_buscar_solo_simbolos(self):
        with mock.patch.object(motor, "buscar") as b:
            for q in ("", "  ", "???", None):
                with self.assertRaises(ValueError):
                    web._busca({"q": q})
        b.assert_not_called()
        with self.assertRaises(ValueError):
            seguimiento.guarda({"consulta": "¿?"})

    def test_pvp_con_el_mas_bajo_de_cada_tienda_y_clave_del_objetivo(self):
        tiendas.guarda([{"host": h, "activa": True} for h in ("a.es", "b.es", "c.es")])
        item = lambda h, u, p: {"titulo": "Catan", "url": f"https://{h}/{u}", "precio": p, "agotado": False, "preventa": False, "estado": ""}    # noqa: E731
        da = {"a.es": [item("a.es", 1, 60), item("a.es", 2, 30)], "b.es": [item("b.es", 1, 30)], "c.es": [item("c.es", 1, 20)]}
        motor.pon_objetivo("c:" + motor.clave_producto("Catan"), "Catan", 15)
        with mock.patch.object(motor, "_tienda", lambda t, *a, **k: (t["host"], da[t["host"]], None)):
            res, _ = motor.buscar("catan")
        self.assertEqual({x["pvp"] for x in res if x["precio"] == 20}, {30})
        self.assertEqual({(x["objetivo_producto"], x["objetivo_clave"]) for x in res}, {(15, "c:" + motor.clave_producto("Catan"))})

    # --- vigiladas
    def _avisos(self, sid):
        with bd.conecta() as c:
            return [(r["titulo"], r["oculto"]) for r in c.execute("SELECT titulo, oculto FROM avisos WHERE seg_id=? ORDER BY id", (sid,))]

    def test_bajar_el_maximo_oculta_el_aviso_sin_olvidarlo(self):
        sid = seguimiento.guarda({"consulta": "catan", "pmax": 50})
        with bd.conecta() as c:
            c.executemany("INSERT INTO avisos(seg_id,ts,tienda,titulo,url,precio,motivo) VALUES(?,1,'a.es',?,?,?,'x')", [(sid, "Catan", "u", 45), (sid, "Catan Junior", "v", 20)])
        seguimiento.guarda({"id": sid, "consulta": "catan", "pmax": 30})
        self.assertEqual(self._avisos(sid), [("Catan", 2), ("Catan Junior", 0)])
        seguimiento.guarda({"id": sid, "consulta": "catan", "pmax": 50})                 # lo vuelves a subir: reaparece, sin mandarlo otra vez
        with bd.conecta() as c:
            seg = dict(c.execute("SELECT * FROM seguimientos WHERE id=?", (sid,)).fetchone())
            nuevos = seguimiento._registra_avisos(c, seg, seguimiento.opciones_de(seg), "todos", [{"url": "u", "tienda": "a.es", "titulo": "Catan", "precio": 45}], 100)
        self.assertEqual((nuevos, self._avisos(sid)[0]), ([], ("Catan", 0)))
        seguimiento.guarda({"id": sid, "consulta": "catan", "pmax": 30, "excluir": "junior"})
        self.assertEqual(self._avisos(sid), [("Catan", 2)])                              # otro producto: fuera del todo

    def test_pausar_no_toca_nada_mas_y_la_borrada_lo_dice(self):
        sid = seguimiento.guarda({"consulta": "catan", "pmax": 30, "nombre": "Mi Catan"})
        seguimiento.pausa(sid, False)
        s = seguimiento.lista()[0]
        self.assertEqual((s["activo"], s["pmax"], s["nombre"]), (0, 30, "Mi Catan"))
        seguimiento.borra(sid)
        for f in (lambda: seguimiento.pausa(sid, True), lambda: seguimiento.guarda({"id": sid, "consulta": "catan"})):
            with self.assertRaisesRegex(ValueError, "ya no existe"):
                f()

    def test_agotado_segun_su_ficha_hasta_la_siguiente_revision(self):
        sid, hace = seguimiento.guarda({"consulta": "catan"}), time.time() - 9 * 3600
        with bd.conecta() as c:
            c.execute("UPDATE seguimientos SET ultima=?, estado='ok' WHERE id=?", (hace, sid))
            c.executemany("INSERT INTO precios(ts,consulta,tienda,titulo,url,precio,agotado,seg_id,preventa) VALUES(?,'x','a.es','Catan',?,?,0,?,0)",
                          [(hace, "u1", 20, sid), (hace, "u2", 30, sid)])
            c.execute("INSERT INTO fichas(url,ts,agotado) VALUES('u1',?,1)", (hace + 60,))
        self.assertEqual([p["mejor"]["precio"] for p in seguimiento.mi_lista()], [30])

    def test_revisar_sigue_con_las_demas_si_una_falla(self):
        for q in ("uno", "dos", "tres"):
            seguimiento.guarda({"consulta": q})
        vistas, dicho = [], []

        def revisa(i, automatica):
            vistas.append(i)
            if len(vistas) == 2:
                raise OSError("x")
            return {}
        with mock.patch.object(seguimiento, "revisa", revisa), mock.patch.object(telegram_bot, "responde", dicho.append), mock.patch("builtins.print"):
            telegram_bot.revisar()
        self.assertEqual(len(vistas), 3)
        self.assertIn("No he podido revisar dos", dicho[-1])

    def test_compactar_deja_el_precio_de_cada_vigilada(self):
        with bd.conecta() as c:
            c.executemany("INSERT INTO precios(ts,consulta,tienda,titulo,url,precio,agotado,seg_id,preventa) VALUES(?,'x','a.es','Catan','u',?,0,?,0)",
                          [(1000, 20, 1), (1001, 21, 1), (1002, 22, 2), (1003, 23, None), (1004, 24, None)])
        bd.limpia()
        with bd.conecta() as c:
            self.assertEqual([tuple(r) for r in c.execute("SELECT seg_id, precio FROM precios ORDER BY precio")], [(1, 20), (2, 22), (None, 23)])


if __name__ == "__main__":
    unittest.main()
