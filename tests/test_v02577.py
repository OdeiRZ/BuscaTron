"""v0.25.77: lo que salió de la quinta revisión completa de la app del 2/1/2027."""
import os
import queue
import re
import tempfile
import threading
import unittest
from unittest import mock

from buscatron import bd, extract, importar, motor, navegador, programador, ritmo, tiendas

P = "https://t.es/?s={q}"


class LoQueSeLeEscribeAlBuscador(unittest.TestCase):
    def test_sin_signos_sueltos(self):                      # con «Imperium:» muchas tiendas dicen que no lo tienen
        for escrito, pedido in (("Twilight Imperium: La profecía de los reyes", "Twilight+Imperium+La+profec%C3%ADa+de+los+reyes"), ("- THE HOOD", "THE+HOOD"),
                                ("«Catan» (base)", "Catan+base"), ("¿Quién es quién?", "Qui%C3%A9n+es+qui%C3%A9n")):
            self.assertEqual(tiendas.url_busqueda(P, escrito), "https://t.es/?s=" + pedido)
            self.assertEqual(tiendas.enlace_busqueda(P, escrito), "https://t.es/?s=" + pedido)

    def test_los_signos_que_son_del_nombre_se_quedan(self):
        for n in ("Spider-Man", "S.H.I.E.L.D", "Dungeons & Dragons", "10' to Kill", "7+1", "---", "Yu-Gi-Oh!Zexal"):
            self.assertEqual(tiendas.limpia_consulta(n), n)

    def test_las_tildes_solo_se_quitan_donde_estorban(self):
        self.assertTrue(tiendas.url_busqueda("https://www.masqueoca.com/b?q={q}", "El Señor: Tiranía").endswith("El+Senor+Tirania"))
        self.assertIn("Tiran%C3%ADa", tiendas.url_busqueda(P, "Tiranía"))
        self.assertEqual(tiendas.url_busqueda("https://t.es/{q-}.htm", "Tiranía: roja"), "https://t.es/Tirania-roja.htm")

    def test_la_pagina_usa_la_misma_lista_de_tiendas_sin_tildes(self):
        with open(os.path.join(os.path.dirname(motor.__file__), "pagina.html"), encoding="utf-8") as f:
            lista = re.search(r"SIN_TILDES=\[([^\]]*)\]", f.read()).group(1)
        self.assertEqual(set(re.findall(r"'([^']+)'", lista)), tiendas.SIN_TILDES)

    def test_la_direccion_de_lo_pegado_no_cambia(self):      # identifica su historial
        with mock.patch.object(tiendas, "carga", lambda: [{"host": "www.masqueoca.com", "plantilla": "https://www.masqueoca.com/b?q={q}"}]):
            self.assertEqual(importar._base_item("www.masqueoca.com", "Catan: Tiranía", ""), "https://www.masqueoca.com/b?q=Catan%3A+Tiran%C3%ADa")


class Nombres(unittest.TestCase):
    URL = "/p/el-senor-de-los-anillos-destino-de-la-comunidad"

    def lee(self, foto, base="https://gameria.es/buscar?s=x"):
        h = (f'<a href="{self.URL}"><img alt="{foto}"></a><h3><a href="{self.URL}">El Señor de los Anillos Destino...</a></h3><span>59,95 €</span>')
        return [x["titulo"] for x in extract.extrae(h, base, "senor anillos destino comunidad")]

    def test_el_de_la_foto_antes_que_el_de_la_direccion(self):
        self.assertEqual(self.lee("El Señor de los Anillos Destino de La Comunidad | Juegos de Mesa | Gameria"), ["El Señor de los Anillos Destino de La Comunidad"])

    def test_si_la_foto_dice_otra_cosa_el_de_la_direccion(self):
        for foto in ("", "Gameria", "Novedad", "El Señor de los Anillos Destino"):
            self.assertEqual(self.lee(foto), ["El senor de los anillos destino de la comunidad"], foto)

    def test_sin_el_nombre_de_la_tienda_detras(self):
        for t, base, sale in (("Catan de Devir | La Cueva Roja", "https://lacuevaroja.com/x", "Catan de Devir"), ("Catan | Edición 2024", "https://t.es/", "Catan | Edición 2024"),
                              ("Catan | Junior", "https://juniorgames.es/", "Catan"), ("Catan", "https://catan.es/", "Catan"), ("| Catan", "https://catan.es/", "| Catan")):
            self.assertEqual(extract._sin_tienda(t, base), sale)

    def test_la_coletilla_en_juegos_de_tablero_no_separa(self):         # La Cueva Roja
        self.assertEqual(motor.clave_producto("Marvel Champions: Heroes Reunidos de Juegos en Juegos de Tablero"), motor.clave_producto("Marvel Champions: Héroes Reunidos"))
        self.assertEqual(motor.clave_producto("Marvel Champions: Wasp de Fantasy Flight Games en Juegos de Cartas"), motor.clave_producto("Marvel Champions: Wasp"))


class Precios(unittest.TestCase):
    def lee(self, tarjeta):
        return [x["precio"] for x in extract.extrae(f'<div><a href="/wasp-1">Fundas Wasp</a>{tarjeta}</div>', "https://t.es/b?q=x", "fundas wasp")]

    def test_el_precio_sin_descuento_es_el_de_antes(self):           # Generación X: guardaba 7,99 € de algo que cuesta 7,59 €
        self.assertEqual(self.lee('<span class="importe3PVPIniSinDTO">7,99 €</span><span class="importe3PVPIni">7,59 €</span><i>-</i><i>5</i><i>%</i>'), [7.59])
        self.assertEqual(self.lee('<span class="precio-sin-descuento">7,99 €</span><span class="precio">7,59 €</span>'), [7.59])

    def test_si_no_hay_rebaja_el_unico_que_hay(self):
        self.assertEqual(self.lee('<span class="importe3PVPIniSinDTO"></span><span class="importe3PVPIni">44,99 €</span>'), [44.99])
        self.assertEqual(self.lee('<span class="precio-sin-descuento">44,99 €</span>'), [44.99])
        self.assertEqual(self.lee('<div class="ficha sin-descuento"><span class="precio">44,99 €</span></div>'), [44.99])


class Copias(unittest.TestCase):
    def test_las_copias_de_antes_de_actualizar_no_echan_a_las_diarias(self):
        with tempfile.TemporaryDirectory() as d, mock.patch.object(bd, "RUTA", os.path.join(d, "t.db")), mock.patch.object(programador.cfg, "RAIZ", d):
            bd.conecta().close()
            c = os.path.join(d, "copias")
            os.mkdir(c)
            otras = [f"buscatron-antes-v0.25.{n}.db" for n in range(70, 79)]
            diarias = [f"buscatron-202612{n:02}.db" for n in range(1, 10)]
            for f in otras + diarias:
                open(os.path.join(c, f), "w").close()
            programador.copia_de_seguridad()
            quedan = os.listdir(c)
            self.assertEqual([f for f in otras if f not in quedan], [])
            self.assertEqual(sum(bool(re.fullmatch(r"buscatron-\d{8}\.db", f)) for f in quedan), programador.COPIAS)
            self.assertIn(diarias[-1], quedan)


class ChromeEnReposo(unittest.TestCase):
    def hilo(self, ocioso):
        ctx = mock.MagicMock()
        ctx.pages = [mock.MagicMock(url="https://a.es/", content=lambda: "<html>" + "x" * 5000)]
        ctx.pages[0].goto.return_value.status = 200
        pw = mock.MagicMock()
        pw.return_value.__enter__.return_value.chromium.launch_persistent_context.return_value = ctx
        ps = [mock.patch("playwright.sync_api.sync_playwright", pw), mock.patch.object(navegador, "OCIOSO", ocioso), mock.patch.object(navegador, "ejecutable", lambda: "x"),
              mock.patch.object(ritmo, "justo_antes"), mock.patch.object(ritmo, "comprueba_url"), mock.patch.object(ritmo, "falta", lambda u: 0),
              mock.patch.object(ritmo, "prohibidas", frozenset)]
        for p in ps:
            p.start()
            self.addCleanup(p.stop)
        h = navegador._Hilo(False)
        h.start()
        self.assertTrue(h.listo.wait(5))
        return h, ctx

    def test_se_cierra_solo_y_deja_de_ocupar_memoria(self):
        h, ctx = self.hilo(0.2)
        h.join(5)
        self.assertFalse(h.is_alive())
        ctx.close.assert_called_once()
        self.assertIsNone(h.error)
        self.assertTrue(h.a_proposito)              # lo que llegara en ese instante va a un Chrome nuevo

    def test_mientras_haya_paginas_sigue(self):
        h, ctx = self.hilo(1.5)
        for _ in range(4):
            sal = queue.Queue()
            h.cola.put(("https://a.es/", sal, 0, threading.Event()))
            self.assertEqual(sal.get(timeout=5)[0], 200)
            self.assertTrue(h.is_alive())
        ctx.close.assert_not_called()
        h.cola.put((None, None, 0, None))
        h.join(5)


if __name__ == "__main__":
    unittest.main()
