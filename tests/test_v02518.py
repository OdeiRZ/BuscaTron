"""v0.25.18: ocultar el producto entero, lista de tiendas ilegible y restos de la parada automática."""
import os
import tempfile
import unittest
from unittest import mock

from buscatron import ajustes, bd, motor, ritmo, seguimiento, tiendas


class Arreglos(unittest.TestCase):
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

    def test_ocultar_tambien_una_variante_nueva(self):
        motor.ignora("Marvel Champions La Tiranía de Cráneo Rojo")
        nueva = "Marvel Champions La Tiranía de Cráneo Rojo | Cinco escenarios"        # llega sola, otro día
        g = motor.grupos([nueva], "tirania craneo rojo")[0]["grupo"]
        self.assertTrue(motor.es_oculto(g, motor.grupos_ocultos()))
        otro = motor.grupos(["Marvel Champions La Sombra del Titán Loco"], "titan loco")[0]["grupo"]
        self.assertFalse(motor.es_oculto(otro, motor.grupos_ocultos()))            # lo demás no se esconde

    def test_ocultar_en_avisos(self):
        sid = seguimiento.guarda({"consulta": "tirania craneo rojo"})
        with bd.conecta() as c:
            for i, t in enumerate(("Marvel Champions La Tiranía de Cráneo Rojo | Cinco escenarios", "Marvel Champions Civil War")):
                c.execute("INSERT INTO avisos(seg_id,ts,tienda,titulo,url,precio) VALUES(?,?,?,?,?,30)", (sid, i, "t", t, f"u{i}"))
        motor.ignora("Marvel Champions La Tiranía de Cráneo Rojo")
        self.assertEqual([a["titulo"] for a in seguimiento.avisos()], ["Marvel Champions Civil War"])

    def test_lista_ilegible_no_es_tienda_caida(self):
        t = {"host": "a.es", "activa": True, "plantilla": "https://a.es/?q={q}"}
        with mock.patch.object(motor, "_tienda_viva", side_effect=ritmo.SinLista("en uso")), mock.patch.object(motor, "marca_caida") as caida:
            r = motor._tienda_base(t, "x")
        self.assertEqual(r[2], motor.NO_CONSULTADA)
        self.assertFalse(motor.es_caida(r[2]))
        caida.assert_not_called()
        motor.registra_estado({"a.es": {"brutos": 0, "error": r[2]}}, "x")
        with bd.conecta() as c:
            self.assertEqual(c.execute("SELECT COUNT(*) FROM estado_tiendas").fetchone()[0], 0)

    def test_restos_de_la_parada_automatica(self):
        tiendas.guarda([{"host": "a.es", "activa": False, "parada": {"desde": 1, "motivo": "x"}, "fallos_auto": 2},
                        {"host": "b.es", "activa": True, "no_lee": {"desde": 1}, "fallos_desde": 1},
                        {"host": "c.es", "activa": False, "parada": {"desde": 1}, "bloqueo": {"desde": 1}}])
        t = {x["host"]: x for x in tiendas.carga()}
        self.assertEqual((t["a.es"]["activa"], t["b.es"]["activa"], t["c.es"]["activa"]), (True, True, False))
        self.assertFalse(any(k in x for x in t.values() for k in ("parada", "no_lee", "fallos_auto", "fallos_desde")))



class MiListaSinComparadores(unittest.TestCase):
    def test_ludometro_no_sale(self):
        import time
        d = tempfile.mkdtemp()
        with mock.patch.object(bd, "RUTA", os.path.join(d, "t.db")), mock.patch.object(ajustes, "RUTA", os.path.join(d, "c.json")), \
                mock.patch.object(tiendas, "RUTA", os.path.join(d, "l.json")):
            motor._alias_leido[0] = None
            sid = seguimiento.guarda({"consulta": "motivos siniestros", "pmax": "40"})
            with bd.conecta() as c:
                for t, u, p in (("ludometro.com", "https://ludometro.com/x", 30), ("t.es", "https://t.es/x", 38)):
                    c.execute("INSERT INTO precios(ts,consulta,tienda,titulo,url,precio,agotado,preventa,seg_id) VALUES(1000,'x',?,?,?,?,0,0,?)",
                              (t, "Motivos Siniestros", u, p, sid))
                c.execute("UPDATE seguimientos SET ultima=1000, estado='ok' WHERE id=?", (sid,))
            self.assertEqual(seguimiento.mi_lista()[0]["mejor"]["tienda"], "t.es")
            motor._alias_leido[0] = None


if __name__ == "__main__":
    unittest.main()
