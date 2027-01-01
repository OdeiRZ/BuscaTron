"""v0.25.76: lo que salió de la cuarta revisión completa de la app del 1/1/2027."""
import unittest

from buscatron import extract, motor

BASE = "https://t.es/buscar?s=catan"


def sig(h, base=BASE):
    return extract.analiza(h, base, "catan")[1]


class PaginaSiguiente(unittest.TestCase):
    def test_solo_con_numeros(self):                         # Athenea's Hobby («2») y Comic Stores («02», pagSel)
        self.assertEqual(sig('<a href="/buscar?s=catan&page=1">1</a><a href="/buscar?s=catan&page=2">2</a><a href="/buscar?s=catan&page=3">3</a>'),
                         "https://t.es/buscar?s=catan&page=2")
        self.assertEqual(sig('<a href="/buscar?pagSel=2&s=catan">02</a>'), "https://t.es/buscar?pagSel=2&s=catan")
        self.assertEqual(sig('<a href="/buscar?s=catan&page=1">1</a><a href="/buscar?s=catan&page=3">3</a>', BASE + "&page=2"),
                         "https://t.es/buscar?s=catan&page=3")

    def test_un_numero_que_no_es_la_pagina_siguiente(self):
        for h in ('<a href="/buscar?s=catan&rating=2">2</a>', '<a href="/buscar?s=catan&page=3">3</a>', '<a href="/otra?s=catan&page=2">2</a>',
                  '<a href="/buscar?s=catan&page=1">1</a>', '<a href="https://otra.es/buscar?page=2">2</a>', '<a href="/buscar?page=2">²</a>'):
            self.assertIsNone(sig(h), h)

    def test_carga_mas_al_bajar_y_dice_cuantos_quedan(self):          # Dado Crítico, Ludus Belli, Mazvigo
        for h in ("<p>Has visto 32 de 114 productos</p>", '<ul data-last-page="6"></ul>', r'<script>x("{\"hasNextPage\":true,\"page\":1}")</script>'):
            self.assertEqual(sig(h), "https://t.es/buscar?s=catan&page=2", h)
            self.assertEqual(sig(h, BASE + "&page=2"), "https://t.es/buscar?s=catan&page=3", h)

    def test_en_la_ultima_no_pide_otra(self):
        for h in ("<p>Has visto 114 de 114 productos</p>", '<ul data-last-page="4"></ul>', r'<script>x("{\"hasNextPage\":false}")</script>', "<p>Catan</p>"):
            self.assertIsNone(sig(h, BASE + "&page=4"), h)

    def test_el_enlace_de_siempre_manda(self):
        self.assertEqual(sig('<p>Has visto 32 de 114 productos</p><a rel="next" href="/buscar?s=catan&p=2">Siguiente</a>'), "https://t.es/buscar?s=catan&p=2")


class Productos(unittest.TestCase):
    def lee(self, h, q="marvel champions"):
        return [(x["titulo"], x["precio"]) for x in extract.extrae(h, "https://t.es/buscar?s=x", q)]

    def test_nombre_recortado_sin_texto_en_la_foto(self):        # Ludosaurus
        h = '<a href="/c/50-iron-fist-pack-de-heroe-marvel-champions.html"><img></a><h3><a href="/c/50-iron-fist-pack-de-heroe-marvel-champions.html">{}</a></h3><span>15,29 €</span>'
        self.assertEqual(self.lee(h.format("Iron Fist Pack de Héroe...")), [("Iron fist pack de heroe marvel champions", 15.29)])
        self.assertEqual(self.lee(h.format("Otra cosa distinta...")), [])               # la dirección no es la continuación de ese nombre

    def test_el_logo_no_es_un_producto(self):                    # Mazvigo: «marvel champions», 300 € (el tope del filtro de precios)
        h = '<a href="/"><svg></svg></a><h1>marvel champions</h1><span>300 €</span>'
        self.assertEqual(self.lee(h), [])
        self.assertEqual(self.lee('<a href="/?p=7">Marvel Champions Hulk</a><span>15 €</span>'), [("Marvel Champions Hulk", 15)])
        self.assertEqual(self.lee('<a href="/#3/q=hulk">Marvel Champions Hulk</a><span>15 €</span>'), [("Marvel Champions Hulk", 15)])     # la ferretería


class IdiomaYTipo(unittest.TestCase):
    def test_ediciones_de_fuera(self):
        for t in ("Marvel Champions: Das Kartenspiel - The Hood - DE", "Marvel Champions - Deadpool - FR", "Boite de base marvel champions VF",
                  "Marvel Champions: Il Gioco di Carte – Pack Eroe Wasp", "Marvel champions Captain America FR", "Jeu de stratégie Dune Imperium"):
            self.assertEqual(motor.idioma_de(t), ("otro", True), t)
            self.assertFalse(motor.permite(*motor.idioma_de(t), "castellano"))
        self.assertEqual(motor.idioma_de("Marvel champions: Agents of shield(EN)"), ("en", True))

    def test_las_de_aqui_siguen_siendo_de_aqui(self):
        for t in ("Marvel Champions: Psylocke (ES)", "Marvel Champions: Ms Marvel (SPA)"):
            self.assertEqual(motor.idioma_de(t), ("es", True), t)
        for t in ("El Señor de los Anillos: Destino de La Comunidad", "JUEGO DE CARTAS - DE", "Catan - Juego de mesa de"):
            self.assertEqual(motor.idioma_de(t)[0], "es", t)

    def test_lo_que_no_es_un_juego(self):
        for t in ("Civil War [Blu-ray]", "Civil War (2 DVD) [USA]", "Civil War [USA] [VHS]", "Llavero marvel ty", "Peluche rocket marvel"):
            self.assertTrue(motor.es_no_juego(t), t)
        for t in ("Trivial Pursuit: juego con DVD", "Scene It? The DVD Game", "Marvel Champions: Civil War", "Catan + llavero de regalo"):
            self.assertFalse(motor.es_no_juego(t), t)
        for t in ("Gloomhaven - Pegatinas reutilizables", "La Traición de la Segunda Era: Lanzadados Premium", "Bolsas de Fichas Premium"):
            self.assertEqual(motor.tipo_de(t), "accesorio", t)

    def test_el_mismo_heroe_en_ingles_y_en_castellano(self):
        for a, b in (("Hombre Hormiga", "Ant-Man"), ("Bruja Escarlata", "Scarlet Witch"), ("Miss Marvel", "Ms. Marvel"), ("Capitán América", "Captain America"),
                     ("Doctor Extraño", "Doctor Strange"), ("Lobezno", "Wolverine"), ("Júbilo", "Jubilee"), ("Halcón", "Falcon"), ("Viuda Negra", "Black Widow")):
            k = motor.clave_producto("Marvel Champions: " + b)
            self.assertEqual(motor.clave_producto("Marvel Champions: " + a), k)
            self.assertEqual(motor.clave_producto(f"Marvel Champions: {a} ({b})"), k)
        self.assertNotEqual(motor.clave_producto("Marvel Champions: Hulk"), motor.clave_producto("Marvel Champions: Ant-Man"))


class Envio(unittest.TestCase):
    def test_gratis_desde(self):
        for t, v in (("Envío gratis para pedidos superiores a: 70€ península", 70), ("Envío: Gratis a partir de 60€.", 60), ("envío gratuíto en pedidos superiores a 50€", 50),
                     ("Envío gratuito a partir de 59 €", 59)):
            self.assertEqual(extract.detecta_envio(f"<p>{t}</p>")["gratis_desde"], v, t)
        self.assertIsNone(extract.detecta_envio("<p>Envío: 5 días. Precio a partir de 60 €</p>")["gratis_desde"])


if __name__ == "__main__":
    unittest.main()
