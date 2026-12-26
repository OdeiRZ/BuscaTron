"""v0.25.25: revisión de código del 30/11."""
import os
import tempfile
import time
import unittest
from unittest import mock

from buscatron import ajustes, bd, motor, navegador, seguimiento, tiendas


class Arreglos(unittest.TestCase):
    def setUp(self):
        d = tempfile.mkdtemp()
        self.p = [mock.patch.object(m, "RUTA", os.path.join(d, n)) for m, n in ((bd, "t.db"), (ajustes, "c.json"), (tiendas, "l.json"))]
        for p in self.p:
            p.start()
        motor._alias_leido[0] = None
        motor.ajustes.guarda({"captchas": {}})

    def tearDown(self):
        for p in reversed(self.p):
            p.stop()
        motor._alias_leido[0] = None

    def test_lista_ilegible_no_borra_avisos(self):
        sid = seguimiento.guarda({"consulta": "x"})
        with bd.conecta() as c:
            c.execute("INSERT INTO avisos(seg_id,ts,tienda,titulo,url,precio) VALUES(?,1,'a.es','X','u',10)", (sid,))
        seguimiento.limpia_avisos(sid, [], {"a.es": {"encontrados": 0, "error": motor.NO_CONSULTADA, "caida": False}})
        with bd.conecta() as c:
            self.assertEqual(c.execute("SELECT COUNT(*) FROM avisos").fetchone()[0], 1)

    def test_vigilada_de_la_marca_no_lo_junta_todo(self):
        seguimiento.guarda({"consulta": "La Tiranía de Cráneo Rojo", "incluir": "Marvel Champions"})
        ts = ["Marvel Champions: La Era de Apocalipsis", "Marvel Champions: Héroes Reunidos", "Marvel Champions juego de cartas"]
        self.assertEqual(len({g["grupo"] for g in motor.grupos(ts, "marvel champions", vigilada=True)}), 3)
        ts = ["Marvel Champions: Agentes de S.H.I.E.L.D. (Castellano)", "(03-26-2027 PREVENTA) Agentes de S.H.I.E.L.D."]
        self.assertEqual(len({g["grupo"] for g in motor.grupos(ts, "agentes de shield", vigilada=True)}), 1)

    def test_su_propio_nombre_en_solo_titulos_con_no_es_marca(self):
        seguimiento.guarda({"consulta": "Eternal Decks", "incluir": "Eternal Decks"})
        ts = ["Eternal Decks: juego de cartas cooperativo", "ES NUEVO Eternal Decks juego de mesa cartas español"]
        self.assertEqual(len({g["grupo"] for g in motor.grupos(ts, "Eternal Decks", vigilada=True)}), 1)

    def test_marca_en_singular_o_plural(self):
        seguimiento.guarda({"consulta": "La Tiranía de Cráneo Rojo", "incluir": "Marvel Champion"})
        ts = ["Marvel Champions: La Era de Apocalipsis", "Marvel Champions: Héroes Reunidos"]
        self.assertEqual(len({g["grupo"] for g in motor.grupos(ts, "marvel champions", vigilada=True)}), 2)

    def test_objetivo_de_variante_con_grupo_de_vigilada(self):
        with bd.conecta() as c:
            c.execute("INSERT INTO alias_grupos(de,a,ts) VALUES('c:agente shield cinco','c:agente shield',1)")
            c.execute("INSERT INTO objetivos(clave,titulo,precio,ts) VALUES('c:agente shield cinco','x',40,1)")
        motor._alias_leido[0] = None
        self.assertEqual(motor.clave_objetivo({"grupo": "f:agentes de shield", "titulo": "Agentes de SHIELD"}, motor.objetivos()),
                         "c:agente shield cinco")

    def test_subdominio_de_comparador(self):
        self.assertTrue(seguimiento._descartada("es.ludometro.com"))
        self.assertFalse(seguimiento._descartada("zacatrus.es"))

    def test_captcha_las_revisiones_esperan_tu_busqueda_no(self):
        tiendas.guarda([{"host": "a.es", "activa": True, "plantilla": "https://a.es/?q={q}", "tipo": "tienda"}])
        llamadas = []

        def tienda(t, *a, **k):
            llamadas.append(t["host"])
            raise navegador.Desafio("captcha")
        with mock.patch.object(motor, "_tienda_viva", tienda), mock.patch.object(motor.navegador, "disponible", lambda: False):
            motor.buscar("x", seg_id=1, automatica=True)
            _, inf = motor.buscar("x", seg_id=1, automatica=True)   # otra revisión automática enseguida: no se le pide
            self.assertEqual((inf["a.es"]["error"], inf["a.es"]["caida"]), (motor.ESPERA_CAPTCHA, False))
            motor.buscar("x", seg_id=1)                             # «Revisar ahora» sí
            motor.buscar("x")                                       # y tu búsqueda también
        self.assertEqual(llamadas, ["a.es", "a.es", "a.es"])
        motor.ajustes.guarda({"captchas": {"a.es": 1}})
        with mock.patch.object(motor, "_tienda_consulta", lambda t, *a: ("a.es", [], motor.SIN_COINCIDENCIAS)),                 mock.patch.object(motor.navegador, "disponible", lambda: False):
            motor._tienda_viva({"host": "a.es"}, "x", None, 1, False)     # responde bien: se olvida el captcha
        self.assertEqual(motor._captchas(), {})


if __name__ == "__main__":
    unittest.main()
