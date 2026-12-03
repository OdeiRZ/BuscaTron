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


if __name__ == "__main__":
    unittest.main()
