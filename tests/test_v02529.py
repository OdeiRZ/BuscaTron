"""v0.25.29: un aviso cuya oferta sube de precio dice el precio de ahora (o se quita si ya no cumple)."""
import os
import tempfile
import unittest
from unittest import mock

from buscatron import ajustes, bd, motor, seguimiento, tiendas


class AvisoQueSube(unittest.TestCase):
    def setUp(self):
        d = tempfile.mkdtemp()
        self.p = [mock.patch.object(m, "RUTA", os.path.join(d, n)) for m, n in ((bd, "t.db"), (ajustes, "c.json"), (tiendas, "l.json"))]
        for p in self.p:
            p.start()
        motor._alias_leido[0] = None

    def tearDown(self):
        for p in reversed(self.p):
            p.stop()
        motor._alias_leido[0] = None

    def _aviso(self, precio_ahora):
        sid = seguimiento.guarda({"consulta": "titan loco", "pmax": 39})
        seg = seguimiento.obtiene(sid) if hasattr(seguimiento, "obtiene") else None
        with bd.conecta() as c:
            c.execute("INSERT INTO avisos(seg_id,ts,tienda,titulo,url,precio,motivo) VALUES(?,1,'a.es','X','u',36.3,'cuesta 36,30 €')", (sid,))
            seg = seg or dict(c.execute("SELECT * FROM seguimientos WHERE id=?", (sid,)).fetchone())
        x = {"url": "u", "tienda": "a.es", "titulo": "X", "precio": precio_ahora}
        seguimiento.limpia_avisos(sid, [x], {"a.es": {"encontrados": 1}}, seg)
        with bd.conecta() as c:
            return c.execute("SELECT precio, motivo FROM avisos").fetchall()

    def test_sube_pero_cumple(self):
        (r,) = self._aviso(38.21)
        self.assertEqual(r["precio"], 38.21)
        self.assertIn("38,21", r["motivo"])

    def test_sube_y_ya_no_cumple(self):
        self.assertEqual(self._aviso(39.5), [])

    def test_baja_no_toca(self):
        (r,) = self._aviso(30)
        self.assertEqual(r["precio"], 36.3)


class Comparadores(unittest.TestCase):
    def test_preciosjuegosdemesa_no_es_tienda(self):
        from buscatron import abierta
        self.assertTrue(abierta.descartada("preciosjuegosdemesa.es"))
        self.assertTrue(seguimiento._descartada("preciosjuegosdemesa.es"))
        for d in ("www.ludoku.com", "muevecubos.com"):
            self.assertTrue(seguimiento._descartada(d))


class WebsFueraDeLaLista(AvisoQueSube):
    """v0.25.32: tras el aviso de una tienda falsa por Telegram (7/12)."""

    def _registra(self, res):
        sid = seguimiento.guarda({"consulta": "titan loco", "pmax": 39, "canales": "app,telegram"})
        with bd.conecta() as c:
            seg = dict(c.execute("SELECT * FROM seguimientos WHERE id=?", (sid,)).fetchone())
            for x in res:
                x.setdefault("grupo", "f:titan loco")
            return seg, seguimiento._registra_avisos(c, seg, seguimiento.opciones_de(seg), "todos", res, 2e9)

    def test_web_muy_por_debajo_de_tus_tiendas_no_avisa(self):
        _, n = self._registra([{"url": "m", "tienda": "mesa.es", "titulo": "Titan loco", "precio": 38.21},
                               {"url": "f", "tienda": "falsa.com", "titulo": "Titan loco", "precio": 30.59, "origen": "web"}])
        self.assertEqual([x["url"] for x in n], ["m"])

    def test_web_cerca_avisa_con_advertencia_pero_no_por_telegram(self):
        seg, n = self._registra([{"url": "m", "tienda": "mesa.es", "titulo": "Titan loco", "precio": 38.21},
                                 {"url": "w", "tienda": "otra.es", "titulo": "Titan loco", "precio": 36, "origen": "web"}])
        w = next(x for x in n if x["url"] == "w")
        self.assertIn("no verificada", w["motivo"])
        with mock.patch.object(seguimiento.notifica, "envia", return_value={"telegram": None}) as e:
            seguimiento._envia_avisos(seg, n, 2e9)
        self.assertNotIn("otra.es", e.call_args[0][2])
        self.assertIn("38,21", e.call_args[0][2])
        with mock.patch.object(seguimiento.notifica, "envia") as e:
            seguimiento._envia_avisos(seg, [w], 2e9)
        e.assert_not_called()

    def test_sin_tiendas_tuyas_con_el_juego_avisa_con_advertencia(self):
        _, n = self._registra([{"url": "w", "tienda": "otra.es", "titulo": "Titan loco", "precio": 30, "origen": "web"}])
        self.assertIn("no verificada", n[0]["motivo"])

    def test_al_subir_conserva_la_advertencia(self):
        sid = seguimiento.guarda({"consulta": "titan loco", "pmax": 39})
        with bd.conecta() as c:
            c.execute("INSERT INTO avisos(seg_id,ts,tienda,titulo,url,precio,motivo) VALUES(?,1,'o.es','X','u',36,?)",
                      (sid, "cuesta 36,00 €" + seguimiento.NO_VERIFICADA))
            seg = dict(c.execute("SELECT * FROM seguimientos WHERE id=?", (sid,)).fetchone())
        seguimiento.limpia_avisos(sid, [{"url": "u", "tienda": "o.es", "titulo": "X", "precio": 37, "origen": "web"}], {"o.es": {}}, seg)
        with bd.conecta() as c:
            self.assertIn("no verificada", c.execute("SELECT motivo FROM avisos").fetchone()[0])


class PlantillaConTildes(unittest.TestCase):
    def test_ruta_sin_tildes(self):
        u = tiendas.url_busqueda("https://www.milanuncios.com/anuncios/{q-}.htm?orden=baratos", "La Tiranía de Cráneo Rojo")
        self.assertEqual(u, "https://www.milanuncios.com/anuncios/La-Tirania-de-Craneo-Rojo.htm?orden=baratos")
        u.encode("ascii")
        self.assertEqual(tiendas.url_busqueda("https://x/?q={q}", "Titán"), "https://x/?q=Tit%C3%A1n")


if __name__ == "__main__":
    unittest.main()
