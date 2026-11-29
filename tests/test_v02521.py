"""v0.25.21: en una vigilada, todo lo que encaja con su búsqueda es un solo producto; «S.H.I.E.L.D.» es «shield»."""
import os
import tempfile
import unittest
from unittest import mock

from buscatron import bd, extract, motor


class UnGrupoPorVigilada(unittest.TestCase):
    def setUp(self):
        self.p = mock.patch.object(bd, "RUTA", os.path.join(tempfile.mkdtemp(), "t.db"))
        self.p.start()
        motor._alias_leido[0] = None

    def tearDown(self):
        self.p.stop()
        motor._alias_leido[0] = None

    def test_siglas_con_puntos(self):
        self.assertIn("shield", extract.normaliza("Agentes de S.H.I.E.L.D.").split())
        self.assertIn("3 5", extract.normaliza("versión 3.5"))                 # los números no se juntan

    def test_shield_en_un_grupo(self):
        ts = ["Marvel Champions: Agentes de S.H.I.E.L.D. (Castellano)", "(03-26-2027 PREVENTA) Agentes de S.H.I.E.L.D.",
              "Marvel Champions: Agentes de S.H.I.E.L.D. – Expansión de Campaña", "Fundas Agentes de SHIELD"]
        g = [x["grupo"] for x in motor.grupos(ts, "agentes de shield", vigilada=True)]
        self.assertEqual(len(set(g[:3])), 1)
        self.assertNotEqual(g[3], g[0])                                        # las fundas, aparte

    def test_sin_el_articulo_ni_el_orden(self):
        ts = ["Marvel Champions: La Tiranía de Cráneo Rojo", "Tirania de Craneo Rojo (Expansión Marvel Champions)"]
        self.assertEqual(len({x["grupo"] for x in motor.grupos(ts, "La Tiranía de Cráneo Rojo", vigilada=True)}), 1)

    def test_busqueda_normal_no_cambia(self):
        ts = ["Marvel Champions", "Marvel Champions: La Tiranía de Cráneo Rojo"]
        self.assertEqual(len({x["grupo"] for x in motor.grupos(ts, "marvel champions")}), 2)

    def test_campana_sigue_por_frases(self):
        ts = ["Marvel Champions: Civil War", "Marvel Champions: La Tiranía de Cráneo Rojo"]
        g = {x["grupo"] for x in motor.grupos(ts, "marvel champions", "civil war, tirania", vigilada=True)}
        self.assertEqual(g, {"f:civil war", "f:tirania"})


if __name__ == "__main__":
    unittest.main()
