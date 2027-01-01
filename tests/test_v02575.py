"""v0.25.75: lo que salió de la tercera revisión completa de la app del 1/1/2027."""
import os
import tempfile
import unittest
from unittest import mock

from buscatron import ajustes, bd, extract, importar, motor

BASE = "https://t.es/?s=x"


def lee(h, q="catan", base=BASE):
    return [(x["titulo"], x["precio"], x["agotado"]) for x in extract.extrae(h, base, q)]


def woo(nombre, antes, ahora, n=1):
    """Tarjeta de WooCommerce rebajada: el precio tachado se repite en un texto para lectores de pantalla."""
    return (f'<li><a href="/p/{n}">{nombre}</a><p><del aria-hidden="true"><span>{antes}&nbsp;<span>&euro;</span></span></del> '
            f'<span class="screen-reader-text">El precio original era: {antes}&nbsp;&euro;.</span>'
            f'<ins aria-hidden="true"><span>{ahora}&nbsp;<span>&euro;</span></span></ins>'
            f'<span class="screen-reader-text">El precio actual es: {ahora}&nbsp;&euro;.</span></p></li>')


class PrecioRebajado(unittest.TestCase):
    def test_no_lee_el_tachado(self):
        h = woo("Catan", "11,50", "10,95") + woo("Catan Junior", "1.016,99", "915,30", 2) + woo("Catan Mini", "5", "4", 3)
        self.assertEqual(lee(h), [("Catan", 10.95, False), ("Catan Junior", 915.3, False), ("Catan Mini", 4, False)])

    def test_con_el_euro_delante_y_en_ingles(self):
        for era, es in (("El precio original era: &euro;16,99.", "El precio actual es: &euro;15,30."),
                        ("Original price was: 16,99&nbsp;&euro;.", "Current price is: 15,30&nbsp;&euro;.")):
            h = f'<a href="/p/1">Catan</a><del>&euro;16,99</del><span>{era}</span><ins>&euro;15,30</ins><span>{es}</span>'
            self.assertEqual(lee(h), [("Catan", 15.3, False)], era)

    def test_sin_rebaja_sigue_igual(self):
        self.assertEqual(lee('<a href="/p/1">Catan</a><span>20,00 €</span>'), [("Catan", 20, False)])


class VistaRapida(unittest.TestCase):
    def test_el_agotado_va_detras_del_boton(self):            # MGI: el buscador y las fichas están al mismo nivel (/buscar, /catan)
        uno = ('<article><a href="/{0}"><img alt="{1}"></a><a href="#">Vista rápida</a>{2}'
               '<h3><a href="/{0}">{1}</a></h3><span>{3} €</span></article>')
        h = (uno.format("catan", "Catan", "<span>Agotado</span>", "20,00") + uno.format("catan-junior", "Catan Junior", "", "15,00")
             + uno.format("catan-plus", "Catan Plus", "<span>Fuera de stock</span>", "30,00"))
        self.assertEqual(lee(h, base="https://t.es/buscar?s=catan"), [("Catan", 20, True), ("Catan Junior", 15, False), ("Catan Plus", 30, True)])

    def test_el_aviso_dentro_del_enlace_de_la_foto(self):
        h = ('<li><a href="/p/1"><div>Sin stock</div><img></a><h3><a href="/p/1">Catan</a></h3><span>20,00 €</span></li>'
             '<li><a href="/p/2"><img></a><h3><a href="/p/2">Catan Junior</a></h3><span>15,00 €</span></li>')
        self.assertEqual(lee(h), [("Catan", 20, True), ("Catan Junior", 15, False)])

    def test_el_nombre_recortado_se_completa_con_el_de_la_foto(self):
        h = ('<a href="/14-marvel-champions">Marvel Champions</a><a href="/c/3-silk-pack.html"><img alt="comprar silk marvel champions"></a><a href="#">Vista rápida</a>'
             '<h3><a href="/c/3-silk-pack.html">Silk Pack de Héroe Marvel...</a></h3><span>15,29 €</span>')
        self.assertEqual([x[1] for x in lee(h, "marvel champions", "https://t.es/busqueda?s=x")], [15.29])


class TitulosLimpios(unittest.TestCase):
    def test_avisos_de_la_tienda_pegados_al_nombre(self):
        for sucio in ("¡Oferta! Catan Junior 0 de 5", "Oferta Online Catan Junior", "-12 % Catan Junior", "Catan Junior (-50%)", "0.0(0) Catan Junior",
                      "Catan Junior Agotado", "Catan Junior Producto Agotado", "Catan Junior Reserva. Envío en 5 a 15 días",
                      "Comprar Catan Junior Barato", "comprar Catan Junior", "ugi games toys catan ES NUEVO Catan Junior"):
            self.assertEqual(extract.limpia_titulo(sucio), "Catan Junior", sucio)

    def test_un_nombre_de_verdad_no_se_toca(self):
        for t in ("Nuevo Mundo", "100% Azul", "Reserva Natural", "7 Wonders 2.0 (2020)", "Agotados", "Mercado de ofertas", "Agotado", "Comprar", "5 de 5"):
            self.assertEqual(extract.limpia_titulo(t), t)

    def test_lo_que_pegas_tambien(self):
        t = ("Oferta Online Catan Junior\n16,95 € El precio original era: 16,95 €.15,25 €El precio actual es: 15,25 €.\nAñadir al carrito\n"
             "Catan Plus Agotado\n20,00 €\nLeer más")
        self.assertEqual([(x["titulo"], x["precio"], x["agotado"]) for x in importar.parsea(t, "catan")],
                         [("Catan Junior", 15.25, False), ("Catan Plus", 20, True)])

    def test_el_agotado_del_titulo_no_se_pierde(self):
        self.assertEqual(lee('<a href="/p/1">Catan Junior Agotado</a><span>20,00 €</span>'), [("Catan Junior", 20, True)])
        self.assertEqual(lee('<a href="/p/1">Catan Junior Casi agotado</a><span>20,00 €</span>'), [("Catan Junior", 20, False)])


class MismoProducto(unittest.TestCase):
    def test_la_clase_de_expansion_no_separa(self):
        k = motor.clave_producto("Marvel Champions: Drax")
        for t in ("Marvel Champions Drax Pack de Héroe", "Marvel Champions - Drax Hero Pack", "Marvel Champions: Drax (Expansión de héroe)", "Oferta Online Marvel Champions Drax"):
            self.assertEqual(motor.clave_producto(t), k, t)

    def test_lo_distinto_sigue_separado(self):
        base = motor.clave_producto("Marvel Champions: El juego de cartas")
        for t in ("Marvel Champions Hero Pack", "Marvel Champions: Drax", "Marvel Champions Drax fundas", "Marvel Champions Drax tapete"):
            self.assertNotEqual(motor.clave_producto(t), base, t)
        self.assertEqual(len({motor.clave_producto(t) for t in ("Marvel Champions Drax", "Marvel Champions Drax fundas", "Marvel Champions Drax tapete")}), 3)

    def test_lo_guardado_se_recalcula(self):
        d = tempfile.mkdtemp()
        with mock.patch.object(ajustes, "RUTA", os.path.join(d, "config.json")), mock.patch.object(bd, "RUTA", os.path.join(d, "b.db")):
            with bd.conecta() as c:
                col = [r[1] for r in c.execute("PRAGMA table_info(precios)")]
                v = {"ts": 1, "consulta": "x", "tienda": "t.es", "titulo": "Marvel Champions Drax Hero Pack", "url": "https://t.es/p/1", "precio": 10, "clave": "vieja"}
                v = {k: x for k, x in v.items() if k in col}
                c.execute(f"INSERT INTO precios ({','.join(v)}) VALUES ({','.join('?' * len(v))})", list(v.values()))
            ajustes.guarda({"version_claves": motor.VERSION_CLAVES - 1})
            motor.rellena_claves()
            with bd.conecta() as c:
                self.assertEqual(c.execute("SELECT clave FROM precios").fetchone()[0], motor.clave_producto("Marvel Champions: Drax"))


if __name__ == "__main__":
    unittest.main()
