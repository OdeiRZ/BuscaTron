"""v0.25.29: un aviso cuya oferta sube de precio dice el precio de ahora (o se quita si ya no cumple)."""
import os
import tempfile
import threading
import time
import unittest
from unittest import mock

from buscatron import ajustes, bd, motor, seguimiento, tiendas


def _revisa_con(sid, seg, res, ts=100, modo="todos"):
    """Lo que hace una revisión con estos resultados: retira lo que ya no está y pone al día (o crea) los avisos (v0.25.47:
    la puesta al día va en _registra_avisos, con las mismas reglas con las que se crean)."""
    seguimiento.limpia_avisos(sid, res, {x["tienda"]: {} for x in res})
    with bd.conecta() as c:
        return seguimiento._registra_avisos(c, seg, seguimiento.opciones_de(seg), modo, res, ts)


class AvisoQueSube(unittest.TestCase):
    def __init_subclass__(cls, **k):
        """Las clases que heredan de esta quieren su preparación y sus ayudas, no repetir sus pruebas: cada prueba, una vez."""
        super().__init_subclass__(**k)
        for n in {n for madre in cls.__mro__[1:] for n in vars(madre) if n.startswith("test_")} - set(vars(cls)):
            setattr(cls, n, None)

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
        _revisa_con(sid, seg, [x])
        with bd.conecta() as c:
            return c.execute("SELECT precio, motivo FROM avisos WHERE oculto=0").fetchall()

    def test_sube_pero_cumple(self):
        (r,) = self._aviso(38.21)
        self.assertEqual(r["precio"], 38.21)
        self.assertIn("38,21", r["motivo"])

    def test_sube_y_ya_no_cumple(self):
        self.assertEqual(self._aviso(39.5), [])

    def test_baja_dice_el_de_ahora(self):
        (r,) = self._aviso(30)                  # v0.25.46: también al bajar (lo avisado se guarda aparte, en «avisado»)
        self.assertEqual(r["precio"], 30)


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
            with mock.patch.object(motor.cfg, "carga", return_value=[{"host": "mesa.es"}]):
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

    def test_una_web_de_fuera_ya_vista_no_sirve_de_referencia(self):
        sid = seguimiento.guarda({"consulta": "titan loco", "pmax": 39})
        with bd.conecta() as c:
            c.execute("INSERT INTO precios(ts,consulta,tienda,titulo,url,precio,agotado,seg_id,preventa) VALUES(?,?,?,?,?,?,0,?,0)",
                      (2e9 - 10, "titan loco", "falsa-vieja.com", "Titan loco", "fv", 29, sid))
            seg = dict(c.execute("SELECT * FROM seguimientos WHERE id=?", (sid,)).fetchone())
            seg["ultima"] = 2e9
            res = [{"url": "m", "tienda": "mesa.es", "titulo": "Titan loco", "precio": 38.21, "grupo": "f:titan loco"},
                   {"url": "f", "tienda": "falsa.com", "titulo": "Titan loco", "precio": 30, "origen": "web", "grupo": "f:titan loco"}]
            with mock.patch.object(motor.cfg, "carga", return_value=[{"host": "mesa.es"}]),                  mock.patch.object(motor, "grupos", side_effect=lambda ts, *a, **k: [{"grupo": "f:titan loco"} for _ in ts]):
                n = seguimiento._registra_avisos(c, seg, seguimiento.opciones_de(seg), "todos", res, 2e9)
        self.assertEqual([x["url"] for x in n], ["m"])

    def test_sin_tiendas_tuyas_con_el_juego_avisa_con_advertencia(self):
        _, n = self._registra([{"url": "w", "tienda": "otra.es", "titulo": "Titan loco", "precio": 30, "origen": "web"}])
        self.assertIn("no verificada", n[0]["motivo"])

    def test_al_subir_conserva_la_advertencia(self):
        sid = seguimiento.guarda({"consulta": "titan loco", "pmax": 39})
        with bd.conecta() as c:
            c.execute("INSERT INTO avisos(seg_id,ts,tienda,titulo,url,precio,motivo) VALUES(?,1,'o.es','X','u',36,?)",
                      (sid, "cuesta 36,00 €" + seguimiento.NO_VERIFICADA))
            seg = dict(c.execute("SELECT * FROM seguimientos WHERE id=?", (sid,)).fetchone())
        _revisa_con(sid, seg, [{"url": "u", "tienda": "o.es", "titulo": "X", "precio": 37, "origen": "web"}])
        with bd.conecta() as c:
            self.assertIn("no verificada", c.execute("SELECT motivo FROM avisos WHERE oculto=0").fetchone()[0])


class PlantillaConTildes(unittest.TestCase):
    def test_ruta_sin_tildes(self):
        u = tiendas.url_busqueda("https://www.milanuncios.com/anuncios/{q-}.htm?orden=baratos", "La Tiranía de Cráneo Rojo")
        self.assertEqual(u, "https://www.milanuncios.com/anuncios/La-Tirania-de-Craneo-Rojo.htm?orden=baratos")
        u.encode("ascii")
        self.assertEqual(tiendas.url_busqueda("https://x/?q={q}", "Titán"), "https://x/?q=Tit%C3%A1n")


class HistorialDeLaVigilada(AvisoQueSube):
    def _precio(self, titulo, p, url=None, tienda="t.es", ts=1):
        with bd.conecta() as c:
            c.execute("INSERT INTO precios(ts,consulta,tienda,titulo,url,precio,agotado,seg_id,preventa) VALUES(?,'x',?,?,?,?,0,NULL,0)",
                      (ts, tienda, titulo, url or titulo, p))

    def _min_max(self, sid, g="f:destino de la comunidad"):
        pts = motor.historial_producto(g, seguimiento.filtro_historial(str(sid)))["puntos"]
        return (min(p["precio"] for p in pts), max(p["precio"] for p in pts)) if pts else None

    def test_sin_lo_que_descarta(self):
        sid = seguimiento.guarda({"consulta": "destino de la comunidad", "excluir": "gigante", "pmin": 20})
        self._precio("El Destino de la Comunidad", 59.28)
        self._precio("El Destino de la Comunidad, edición gigante", 10.16)
        self._precio("Inserto compatible con El Destino de la Comunidad", 5)               # un accesorio nunca es el juego (v0.25.72)
        self.assertEqual(min(p["precio"] for p in motor.historial_producto("f:destino de la comunidad")["puntos"]), 10.16)
        self.assertEqual(self._min_max(sid), (59.28, 59.28))

    def test_no_corta_por_su_precio_maximo(self):
        sid = seguimiento.guarda({"consulta": "destino de la comunidad", "pmax": 39})
        self._precio("El Destino de la Comunidad", 59)
        self._precio("El Destino de la Comunidad", 38, url="u2", ts=7200)
        self.assertEqual(self._min_max(sid), (38, 59))

    def test_idioma_ocultos_y_webs_descartadas(self):
        sid = seguimiento.guarda({"consulta": "destino de la comunidad", "castellano": True})
        self._precio("El Destino de la Comunidad", 40)
        self._precio("Destino de la Comunidad English edition", 25, url="en")
        self._precio("El Destino de la Comunidad", 20, url="lk", tienda="ludoku.com")
        self.assertEqual(self._min_max(sid), (40, 40))
        with bd.conecta() as c:
            c.execute("INSERT INTO ignorados(clave,titulo,ts) VALUES(?,?,1)", (motor.clave_producto("El Destino de la Comunidad"), "x"))
        self.assertIsNone(self._min_max(sid))

    def test_seg_raro_no_rompe(self):
        for v in ("no", "", "99999999999999999999", "-1"):
            self.assertIsNone(seguimiento.filtro_historial(v))


class ReferenciaSoloJuegoNuevo(WebsFueraDeLaLista):
    def test_segunda_mano_y_desactivadas_no_son_referencia(self):
        lista = [{"host": "mesa.es"}, {"host": "www.milanuncios.com", "tipo": "segunda_mano"}, {"host": "vieja.es", "activa": False}]
        with mock.patch.object(motor.cfg, "carga", return_value=lista):
            self.assertEqual(seguimiento._tus_tiendas(referencia=True), {"mesa.es"})
            self.assertEqual(seguimiento._tus_tiendas(), {"mesa.es", "milanuncios.com", "vieja.es"})


class Auditoria23(AvisoQueSube):
    """v0.25.41: segunda auditoría del 23/12."""

    def _seg(self, **k):
        sid = seguimiento.guarda({"consulta": "x", "bajo_historico": "15", **k})
        with bd.conecta() as c:
            for i in range(5):                   # precio habitual: 80
                c.execute("INSERT INTO precios(ts,consulta,tienda,titulo,url,precio,agotado,seg_id,preventa) VALUES(?,?,?,?,?,?,0,?,0)",
                          (i, "x", "t", "X", "u", 80, sid))
            return c, dict(c.execute("SELECT * FROM seguimientos WHERE id=?", (sid,)).fetchone())

    def test_quince_por_ciento_nunca_por_encima_del_objetivo(self):
        c, seg = self._seg(objetivo="59")
        with bd.conecta() as c:
            self.assertIsNone(seguimiento._motivo(c, seg, {"url": "u", "precio": 65, "_ts": 100}))          # −19 %, pero > 59
            self.assertIn("objetivo", seguimiento._motivo(c, seg, {"url": "u", "precio": 58, "_ts": 100}))
            sin = dict(seg, objetivo=None, pmax=None)
            self.assertIn("precio habitual", seguimiento._motivo(c, sin, {"url": "u", "precio": 65, "_ts": 100}))
            # el 🎯 del producto también es tu límite
            self.assertIsNone(seguimiento._motivo(c, sin, {"url": "u", "precio": 65, "_ts": 100, "objetivo_producto": 60}))

    def test_ficha_rechazada_cuenta_como_rechazo(self):
        motor._rechazos.clear()
        t = {"host": "t.es"}
        with mock.patch.object(motor.fetch, "get", return_value=(403, "")):
            for u in ("https://t.es/a", "https://t.es/b"):
                motor.ficha({"url": u, "tienda": "t.es"}, [t])
        self.assertGreater(motor.caida_hasta("t.es"), time.time())        # dos 403: espera como si no respondiera
        motor._rechazos.clear()
        motor._caidas.clear()

    def test_telegram_reintenta_el_trozo_que_falla(self):
        from buscatron import notifica
        llamadas = []

        class R:
            def __init__(self, ok): self.ok = ok
            def __enter__(self): return self
            def __exit__(self, *a): return False
            def read(self): return b'{"ok": true}' if self.ok else b'{"ok": false}'

        def abre(req, timeout=0):
            llamadas.append(1)
            if len(llamadas) == 2:
                raise OSError("red")
            return R(True)
        with mock.patch.object(notifica.urllib.request, "urlopen", abre), mock.patch.object(notifica.time, "sleep"):
            notifica.telegram("a" * 3990 + chr(10) * 2 + "b" * 100, {"telegram_token": "k", "telegram_chat": "1"})
        self.assertEqual(len(llamadas), 3)        # 1.º trozo, 2.º falla, 2.º otra vez

    def test_bot_solo_busca_con_la_orden(self):
        from buscatron import telegram_bot
        with mock.patch.object(telegram_bot, "buscar") as b, mock.patch.object(telegram_bot, "responde") as r:
            telegram_bot.atiende("gracias")
            b.assert_not_called()
            self.assertIn("/buscar gracias", r.call_args[0][0])
            telegram_bot.atiende("/buscar civil war")
            b.assert_called_once_with("civil war")

    def test_web_de_fuera_sin_lo_que_no_es_un_juego(self):
        from buscatron import abierta
        webs = [{"titulo": "Zapatillas Vantage talla 42", "precio": 50, "url": "https://w.es/z", "agotado": False, "tienda": "w.es"},
                {"titulo": "Vantage juego de mesa", "precio": 50, "url": "https://w.es/j", "agotado": False, "tienda": "w.es"},
                {"titulo": "Reloj Vantage", "precio": 50, "url": "https://w.es/r", "agotado": False, "tienda": "w.es"},
                {"titulo": "Vantage (Español)", "precio": 50, "url": "https://w.es/juegos-de-mesa/vantage", "agotado": False, "tienda": "w.es"}]
        with mock.patch.object(motor.cfg, "carga", return_value=[]), mock.patch.object(abierta, "busca", return_value=(webs, None)),              mock.patch.object(motor, "corrige_stock"):
            res, _ = motor.buscar("vantage", abierta=True, hosts=[])
        # con una palabra, que lo diga el título o la dirección (v0.25.46): el reloj fuera, «Vantage (Español)» en /juegos-de-mesa/ dentro
        self.assertEqual(sorted(x["url"] for x in res), ["https://w.es/j", "https://w.es/juegos-de-mesa/vantage"])


class Auditoria23b(AvisoQueSube):
    """v0.25.42: tercera pasada del 23/12."""

    def _post(self, ruta, c):
        from buscatron import web
        return web.Handler._post(web.Handler.__new__(web.Handler), ruta, c)

    def test_detectar_envio_no_pide_nada_a_una_tienda_solo_enlace(self):
        lista = [{"host": "www.milanuncios.com", "manual": True}, {"host": "b.es", "bloqueo": {"desde": 1}}]
        with mock.patch.object(tiendas, "carga", return_value=lista), mock.patch.object(motor.fetch, "get") as get:
            for h in ("www.milanuncios.com", "b.es"):
                with self.assertRaises(ValueError):
                    self._post("/api/envio_detectar", {"host": h})
        get.assert_not_called()

    def test_ajustes_solo_lo_editable(self):
        ajustes.guarda({"avisos_vistos": 50, "captchas": {"x.es": 1}})
        self._post("/api/ajustes", {"paginas": 2, "avisos_vistos": 0, "captchas": {}, "version_claves": 0})
        a = ajustes.carga()
        self.assertEqual((a["paginas"], a["avisos_vistos"], a["captchas"]), (2, 50, {"x.es": 1}))

    def test_subdominio_de_una_tienda_que_te_bloqueo(self):
        from buscatron import ritmo
        tiendas.guarda([{"host": "dungeonmarvels.com", "bloqueo": {"desde": 1}, "activa": False}])
        ritmo._bloqueadas[:] = [None, frozenset()]
        for u in ("https://dungeonmarvels.com/x", "https://www.dungeonmarvels.com/x", "https://m.dungeonmarvels.com/x"):
            with self.assertRaises(ritmo.Prohibida):
                ritmo.espera(u)
        ritmo._bloqueadas[:] = [None, frozenset()]

    def test_busqueda_abierta_salta_subdominios_de_tus_tiendas(self):
        from buscatron import abierta
        urls = ["https://m.dungeonmarvels.com/p", "https://tienda.zacatrus.es/p", "https://otra.es/p"]
        with mock.patch.object(abierta, "buscadores", return_value=(urls, [])),              mock.patch.object(abierta, "_lee_pagina", side_effect=lambda u, q: (200, [{"url": u, "titulo": q, "precio": 1}])) as lee:
            abierta.busca("x", excluir_hosts={"dungeonmarvels.com", "zacatrus.es"})
        self.assertEqual([c.args[0] for c in lee.call_args_list], ["https://otra.es/p"])


class BusquedaRepetida(unittest.TestCase):
    def test_la_misma_busqueda_en_marcha_no_se_lanza_otra_vez(self):
        import threading
        from buscatron import web
        suelta, llamadas = threading.Event(), []
        def busca(c):
            llamadas.append(c["q"])
            suelta.wait(5)
            return {"resultados": []}
        with mock.patch.object(web, "busca", busca), mock.patch.object(web.progreso, "tarea", mock.MagicMock()):
            a = web.lanza_busqueda({"q": "titan", "asincrono": True, "clave": "k1"})
            b = web.lanza_busqueda({"q": "titan", "asincrono": True, "clave": "k1"})     # el reintento de la página
            c = web.lanza_busqueda({"q": "titan", "asincrono": True, "clave": "k2"})     # otra búsqueda igual: va aparte
            time.sleep(0.3)
            suelta.set()
            time.sleep(0.3)
        self.assertEqual(a, b)
        self.assertNotEqual(a, c)
        self.assertEqual(llamadas, ["titan", "titan"])
        self.assertNotIn("clave", web.estado_trabajo(a["trabajo"]))



class RevisionIndependiente(AvisoQueSube):
    """v0.25.44: lo que encontró la revisión de código de v0.25.29 a v0.25.43."""

    def _vig(self, **k):
        sid = seguimiento.guarda({"consulta": "titan loco", "pmax": 39, **k})
        with bd.conecta() as c:
            return sid, dict(c.execute("SELECT * FROM seguimientos WHERE id=?", (sid,)).fetchone())

    def _pon_aviso(self, sid, precio, motivo="cuesta 30,00 €, por debajo de tu objetivo de 39,00 €", ts=1, pendiente=0):
        with bd.conecta() as c:
            c.execute("INSERT INTO avisos(seg_id,ts,tienda,titulo,url,precio,motivo,pendiente) VALUES(?,?,'a.es','X','u',?,?,?)",
                      (sid, ts, precio, motivo, pendiente))

    def _precio(self, sid, ts, precio, agotado=0):
        with bd.conecta() as c:
            c.execute("INSERT INTO precios(ts,consulta,tienda,titulo,url,precio,agotado,seg_id,preventa) VALUES(?,'x','a.es','X','u',?,?,?,0)",
                      (ts, precio, agotado, sid))

    def _fila(self):
        with bd.conecta() as c:
            return c.execute("SELECT precio, avisado, motivo FROM avisos WHERE oculto=0 ORDER BY ts DESC").fetchone()

    def _vig_tg(self):
        sid, seg = self._vig()
        seg["canales"] = "app,telegram"
        return sid, seg

    def _envia(self, seg, n, ts, ok):
        with mock.patch.object(seguimiento.notifica, "envia", return_value={"telegram": None if ok else "sin red"}):
            seguimiento._envia_avisos(seg, n, ts)

    def _limpia(self, sid, seg, precio, **x):
        _revisa_con(sid, seg, [{"url": "u", "tienda": "a.es", "titulo": "X", "precio": precio, **x}], 100,
                    motor.modo_idioma(bool(seg["castellano"]), seguimiento.opciones_de(seg).get("idioma")))

    def _nuevo(self, sid, precio):
        with bd.conecta() as c:
            return seguimiento._apunta_aviso(c, sid, {"url": "u", "tienda": "a.es", "titulo": "X", "precio": precio}, 200)

    def test_sube_y_vuelve_al_precio_avisado_no_se_reenvia(self):
        sid, seg = self._vig()
        self._pon_aviso(sid, 30)
        self._limpia(sid, seg, 32)
        self.assertEqual(tuple(self._fila())[:2], (32, 30))          # dice el de ahora y recuerda a cuánto se avisó
        self._limpia(sid, seg, 30)                                    # vuelve a 30: el aviso lo dice…
        self.assertEqual(tuple(self._fila())[:2], (30, 30))
        self.assertFalse(self._nuevo(sid, 30))                        # …pero no se avisa otra vez
        self._limpia(sid, seg, 32)
        self.assertFalse(self._nuevo(sid, 31))                        # ni a 31 (ya se avisó a 30)
        self._limpia(sid, seg, 28)                                    # baja de lo avisado: aviso nuevo, a 28
        self.assertEqual(tuple(self._fila())[:2], (28, 28))
        with bd.conecta() as c:                                       # el de 30 queda oculto: recuerda que avisó
            # (v0.25.64: con su propia marca, 3: lo ocultó BuscaTron, no tú)
            self.assertEqual(c.execute("SELECT COUNT(*) FROM avisos WHERE oculto=3").fetchone()[0], 1)

    def test_vuelve_a_estar_disponible_sigue_al_subir(self):
        sid, seg = self._vig(pmax="")
        seg["pmax"] = None
        self._precio(sid, 0, 30, agotado=1)                           # antes del aviso estaba agotado
        self._pon_aviso(sid, 30, "vuelve a estar disponible a 30,00 €")
        self._limpia(sid, seg, 31)
        self.assertTrue(self._fila()["motivo"].startswith("vuelve a estar disponible a 31,00 €"))

    def test_lo_visto_en_esta_revision_no_cuenta_como_antes(self):
        sid, seg = self._vig(pmax="", bajo_historico="15")
        seg["pmax"] = None
        with bd.conecta() as c:
            for i, p in enumerate((80, 80, 80, 80)):                  # su precio habitual: 80
                c.execute("INSERT INTO precios(ts,consulta,tienda,titulo,url,precio,agotado,seg_id,preventa) VALUES(?,?,?,?,?,?,0,?,0)",
                          (i, "x", "a.es", "X", "u", p, sid))
            c.execute("INSERT INTO precios(ts,consulta,tienda,titulo,url,precio,agotado,seg_id,preventa) VALUES(150,'x','a.es','X','u',66,0,?,0)", (sid,))
        self._pon_aviso(sid, 60, "un 25 % más barato que su precio habitual (80,00 €)", ts=10)
        self._limpia(sid, seg, 66)                                    # la revisión empezó en 100: el 66 guardado en 150 no es «antes»
        self.assertIn("80,00", self._fila()["motivo"])

    def test_conserva_advertencias_y_pone_al_dia_lo_pegado(self):
        sid, seg = self._vig()
        self._pon_aviso(sid, 30, "cuesta 30,00 €, por debajo de tu objetivo de 39,00 € · ⚠️ 50 % más barato que en tus demás tiendas "
                                 "(60,00 €): puede ser un chollo o un error, compruébalo · precio pegado a mano hace 30 h, sin comprobar en directo")
        otras = [{"url": f"o{i}", "tienda": f"t{i}.es", "titulo": "X", "precio": 60, "grupo": "g"} for i in range(3)]
        _revisa_con(sid, seg, [{"url": "u", "tienda": "a.es", "titulo": "X", "precio": 33, "grupo": "g",
                                "importado": time.time() - 3600}] + otras)
        m = self._fila()["motivo"]
        self.assertIn("45 % más barato que en tus demás tiendas", m)  # el porcentaje de ahora (33 frente a 60), no el de antes
        self.assertIn("precio pegado a mano hace 1 h", m)
        self.assertNotIn("hace 30 h", m)

    def test_precio_raro_sigue_tras_varios_cambios(self):
        sid, seg = self._vig()
        self._pon_aviso(sid, 30)
        otras = [{"url": f"o{i}", "tienda": f"t{i}.es", "titulo": "X", "precio": 60, "grupo": "g"} for i in range(3)]
        for p in (31, 32, 33):
            _revisa_con(sid, seg, [{"url": "u", "tienda": "a.es", "titulo": "X", "precio": p, "grupo": "g"}] + otras)
        self.assertIn("más barato que en tus demás tiendas", self._fila()["motivo"])

    def test_una_preventa_barata_no_es_la_referencia(self):
        with mock.patch.object(motor.cfg, "carga", return_value=[{"host": "mesa.es"}, {"host": "pre.es"}]):
            sid, seg = self._vig(pmax="50")
            res = [{"url": "m", "tienda": "mesa.es", "titulo": "Titan loco", "precio": 45, "grupo": "g"},
                   {"url": "p", "tienda": "pre.es", "titulo": "Titan loco", "precio": 30, "preventa": True, "grupo": "g"},
                   {"url": "f", "tienda": "falsa.com", "titulo": "Titan loco", "precio": 28, "origen": "web", "grupo": "g"}]
            with bd.conecta() as c:
                n = seguimiento._registra_avisos(c, seg, dict(seguimiento.opciones_de(seg), preventas=True), "todos", res, 2e9)
        self.assertNotIn("f", [x["url"] for x in n])                 # 28 frente a 45 (no frente a la preventa de 30): sospechosa

    def test_telegram_no_reintenta_un_400(self):
        from buscatron import notifica
        import urllib.error
        llamadas = []

        class R:
            def __enter__(self): return self
            def __exit__(self, *a): return False
            def read(self): return b'{"ok": true}'

        def abre(req, timeout=0):
            llamadas.append(1)
            if len(llamadas) == 2:
                raise urllib.error.HTTPError("u", 400, "Bad Request", {}, None)
            return R()
        with mock.patch.object(notifica.urllib.request, "urlopen", abre), mock.patch.object(notifica.time, "sleep"):
            notifica.telegram("a" * 3990 + chr(10) * 2 + "b" * 100, {"telegram_token": "k", "telegram_chat": "1"})     # el principio llegó: cuenta como enviado (v0.25.56)
        self.assertEqual(len(llamadas), 2)

    def test_una_busqueda_colgada_no_atrapa_las_nuevas(self):
        from buscatron import web
        with web._cerrojo_trabajos:
            web.TRABAJOS["viejo"] = {"estado": "buscando", "ts": time.time() - 30, "clave": "vieja"}
        with mock.patch.object(web, "busca", lambda c: {"resultados": []}), mock.patch.object(web.progreso, "tarea", mock.MagicMock()):
            r = web.lanza_busqueda({"q": "titan", "asincrono": True, "clave": "nueva"})
            sin = web.lanza_busqueda({"q": "titan", "asincrono": True})
        self.assertNotIn("viejo", (r["trabajo"], sin["trabajo"]))      # solo se junta el reintento con su misma clave
        with web._cerrojo_trabajos:
            web.TRABAJOS.pop("viejo", None)

    def test_dos_fichas_rechazadas_en_una_revision_hacen_esperar(self):
        # v0.25.47: lo prudente. Una ficha que responde no borra los rechazos (solo un listado entero que responde): dos rechazos
        # en la misma revisión son una tienda que te está rechazando, y seguir pidiéndole es lo que acaba en bloqueo
        motor._rechazos.clear()
        motor._caidas.clear()
        respuestas = iter([(403, ""), (200, "<html></html>"), (403, "")])
        with mock.patch.object(motor.fetch, "get", lambda *a, **k: next(respuestas)):
            for u in ("https://t.es/a", "https://t.es/b", "https://t.es/c"):
                motor.ficha({"url": u, "tienda": "t.es"}, [{"host": "t.es"}])
        self.assertGreater(motor.caida_hasta("t.es"), time.time())
        motor._rechazos.clear()
        motor._caidas.clear()

    def test_el_precio_de_la_grafica_dice_de_cuando_es(self):
        from buscatron import historico
        import datetime
        hoy = datetime.date(2026, 12, 23)
        d = {"minimo": 30, "maximo": 50, "actual": 45, "ts": time.mktime((2026, 11, 15, 12, 0, 0, 0, 0, -1))}
        self.assertTrue(any(f.startswith("El 15/11, cuando leíste la gráfica, 45,00 €") for f in historico.frases(d, hoy)))
        self.assertTrue(any(f.startswith("Ahora 45,00 €") for f in historico.frases({**d, "ts": None}, hoy)))


class TiendaConWww(AvisoQueSube):
    """v0.25.45: «ecomimos.com» con su búsqueda en «www.ecomimos.com» es la misma tienda."""

    def _post(self, c):
        from buscatron import web
        return web.Handler._cambia_tiendas(web.Handler.__new__(web.Handler), c)

    def test_editar_no_la_convierte_en_otra_web(self):
        pl = "https://www.ecomimos.com/buscar?controller=search&search_query={q}"
        tiendas.guarda([{"host": "ecomimos.com", "activa": True, "plantilla": pl, "js": True, "envio_auto": {"coste": 4.5}}])
        l = self._post({"editar": "ecomimos.com", "nombre": "Ecomimos", "url": pl, "envio": "3"})
        t = l[0]
        self.assertEqual((t["host"], t["plantilla"], t.get("js"), t.get("envio_auto"), t["envio"]), ("ecomimos.com", pl, True, {"coste": 4.5}, 3.0))

    def test_anadir_con_www_no_la_duplica(self):
        tiendas.guarda([{"host": "ecomimos.com", "activa": True, "plantilla": None}])
        self.assertEqual([t["host"] for t in self._post({"anadir": "www.ecomimos.com"}) if "ecomimos" in t["host"]], ["ecomimos.com"])


class SegundaRevision(RevisionIndependiente):
    """v0.25.46: lo que encontró la revisión de código de v0.25.44 y v0.25.45."""

    def test_vuelve_a_estar_disponible_pero_agotado_se_quita(self):
        sid, seg = self._vig(pmax="")
        seg["pmax"] = None
        seg["sin_agotados"] = 0
        self._pon_aviso(sid, 30, "vuelve a estar disponible a 30,00 €")
        self._limpia(sid, seg, 31, agotado=True)
        self.assertIsNone(self._fila())

    def test_al_bajar_sin_motivo_se_quita(self):
        sid, seg = self._vig()
        self._pon_aviso(sid, 30)
        seg["pmax"] = 20                                              # ya no cumple a ningún precio de estos
        self._limpia(sid, seg, 29)
        self.assertIsNone(self._fila())

    def test_idioma_al_dia(self):
        sid, seg = self._vig()
        self._pon_aviso(sid, 30, "cuesta 30,00 €, por debajo de tu objetivo de 39,00 € · idioma sin confirmar")
        self._limpia(sid, seg, 31, idioma="es", idioma_seguro=True)     # su ficha ya lo confirmó
        self.assertNotIn("idioma sin confirmar", self._fila()["motivo"])

    def test_una_ficha_que_responde_no_borra_un_rechazo_del_listado(self):
        motor._rechazos.clear()
        motor._caidas.clear()
        motor.registra_rechazo("t.es", "rechazó la página siguiente (error 403)")      # página 2 rechazada
        with mock.patch.object(motor.fetch, "get", return_value=(200, "<html></html>")):
            motor.ficha({"url": "https://t.es/a", "tienda": "t.es"}, [{"host": "t.es"}])
        motor.registra_rechazo("t.es", "rechazó la página siguiente (error 403)")      # y otra vez: dos seguidos
        self.assertGreater(motor.caida_hasta("t.es"), time.time())
        motor._rechazos.clear()
        motor._caidas.clear()

    def test_telegram_espera_lo_que_pide_un_429(self):
        from buscatron import notifica
        import io
        import urllib.error
        llamadas, esperas = [], []

        class R:
            def __enter__(self): return self
            def __exit__(self, *a): return False
            def read(self): return b'{"ok": true}'

        def abre(req, timeout=0):
            llamadas.append(1)
            if len(llamadas) == 2:
                raise urllib.error.HTTPError("u", 429, "Too Many", {}, io.BytesIO(b'{"parameters": {"retry_after": 7}}'))
            return R()
        with mock.patch.object(notifica.urllib.request, "urlopen", abre), mock.patch.object(notifica.time, "sleep", esperas.append):
            notifica.telegram("a" * 3990 + chr(10) * 2 + "b" * 100, {"telegram_token": "k", "telegram_chat": "1"})
        self.assertEqual((len(llamadas), esperas), (3, [7]))


class TerceraRevision(RevisionIndependiente):
    """v0.25.47: lo que encontró la revisión de código de v0.25.46."""

    def test_vuelve_a_estar_disponible_agotado_al_mismo_precio_se_quita(self):
        sid, seg = self._vig(pmax="")
        seg["pmax"], seg["sin_agotados"] = None, 0
        self._pon_aviso(sid, 30, "vuelve a estar disponible a 30,00 €")
        self._limpia(sid, seg, 30, agotado=True)
        self.assertIsNone(self._fila())

    def test_idioma_al_dia_aunque_no_cambie_el_precio(self):
        sid, seg = self._vig()
        self._pon_aviso(sid, 30, "cuesta 30,00 €, por debajo de tu objetivo de 39,00 € · idioma sin confirmar")
        self._limpia(sid, seg, 30, idioma="es", idioma_seguro=True)
        self.assertNotIn("idioma sin confirmar", self._fila()["motivo"])

    def test_una_web_que_baja_a_un_precio_sospechoso_no_se_queda(self):
        with mock.patch.object(motor.cfg, "carga", return_value=[{"host": "mesa.es"}]):
            sid, seg = self._vig()
            with bd.conecta() as c:
                c.execute("INSERT INTO avisos(seg_id,ts,tienda,titulo,url,precio,motivo) VALUES(?,1,'falsa.com','X','f',30,'cuesta 30,00 €')", (sid,))
            _revisa_con(sid, seg, [{"url": "m", "tienda": "mesa.es", "titulo": "X", "precio": 32, "grupo": "g"},
                                   {"url": "f", "tienda": "falsa.com", "titulo": "X", "precio": 12, "grupo": "g", "origen": "web"}])
            with bd.conecta() as c:
                self.assertEqual(c.execute("SELECT COUNT(*) FROM avisos WHERE url='f'").fetchone()[0], 0)

    def test_busqueda_abierta_de_una_palabra_en_una_web_de_juegos(self):
        from buscatron import abierta
        webs = [{"titulo": "Wingspan", "precio": 50, "url": "https://juegosdemesa.es/wingspan-123.html", "agotado": False, "tienda": "juegosdemesa.es"},
                {"titulo": "Wingspan", "precio": 20, "url": "https://libros.es/wingspan.html", "agotado": False, "tienda": "libros.es"}]
        with mock.patch.object(motor.cfg, "carga", return_value=[]), mock.patch.object(abierta, "busca", return_value=(webs, None)), \
             mock.patch.object(motor, "corrige_stock"):
            res, _ = motor.buscar("wingspan", abierta=True, hosts=[])
        self.assertEqual([x["tienda"] for x in res], ["juegosdemesa.es"])

    def test_migracion_avisado_desde_el_historial(self):
        sid, seg = self._vig()
        with bd.conecta() as c:
            c.execute("INSERT INTO precios(ts,consulta,tienda,titulo,url,precio,agotado,seg_id,preventa) VALUES(1000,'x','a.es','X','u',30,0,?,0)", (sid,))
            c.execute("INSERT INTO avisos(seg_id,ts,tienda,titulo,url,precio,motivo) VALUES(?,1000,'a.es','X','u',34,'cuesta 34,00 €')", (sid,))
            bd._prepara(c)                     # lo que hace al arrancar
            self.assertEqual(c.execute("SELECT avisado FROM avisos").fetchone()[0], 30)

    def test_telegram_429_largo_o_raro(self):
        from buscatron import notifica
        import io
        import urllib.error
        for cuerpo, espera in ((b'{"parameters": null}', 3), (b'{"parameters": {"retry_after": null}}', 3)):
            llamadas, esperas = [], []

            class R:
                def __enter__(self): return self
                def __exit__(self, *a): return False
                def read(self): return b'{"ok": true}'

            def abre(req, timeout=0, cuerpo=cuerpo):
                llamadas.append(1)
                if len(llamadas) == 2:
                    raise urllib.error.HTTPError("u", 429, "Too Many", {}, io.BytesIO(cuerpo))
                return R()
            with mock.patch.object(notifica.urllib.request, "urlopen", abre), mock.patch.object(notifica.time, "sleep", esperas.append):
                notifica.telegram("a" * 3990 + chr(10) * 2 + "b" * 100, {"telegram_token": "k", "telegram_chat": "1"})
            self.assertEqual(esperas, [espera])


class CuartaRevision(RevisionIndependiente):
    """v0.25.48: lo que encontró la revisión de código de v0.25.47."""

    def test_el_aviso_del_porcentaje_sigue_con_la_oferta_en_pie(self):
        sid, seg = self._vig(pmax="", bajo_historico="20")
        seg["pmax"] = None
        for i in range(4):
            self._precio(sid, i, 40)                                  # su precio habitual: 40
        self._pon_aviso(sid, 30, "un 25 % más barato que su precio habitual (40,00 €)", ts=10)
        for t in range(20, 120, 10):                                  # diez revisiones más a 30 €: la oferta sigue igual
            self._precio(sid, t + 5, 30)
            _revisa_con(sid, seg, [{"url": "u", "tienda": "a.es", "titulo": "X", "precio": 30}], t)
        self.assertIsNotNone(self._fila())                            # el aviso sigue (frente a lo visto antes de él)

    def test_un_aviso_sin_enviar_tambien_se_pone_al_dia(self):
        sid, seg = self._vig()
        self._pon_aviso(sid, 30, pendiente=1)
        self._limpia(sid, seg, 45)                                    # por encima del objetivo: ya no avisaría
        self.assertIsNone(self._fila())

    def test_agotado_solo_en_su_ficha_lee_la_ficha_de_la_oferta_con_aviso(self):
        sid, seg = self._vig(pmax="")
        x = {"url": "u", "tienda": "a.es", "titulo": "X", "precio": 50}       # sin motivo propio: solo tiene su aviso
        self._pon_aviso(sid, 30, "vuelve a estar disponible a 30,00 €")
        fichas = []
        with mock.patch.object(motor, "buscar", return_value=([dict(x)], {"a.es": {}})), \
             mock.patch.object(motor, "ficha", side_effect=lambda y, l: fichas.append(y["url"]) or {"idioma": None, "agotado": True, "preventa": None}):
            seguimiento.revisa(sid, enviar=False)
        self.assertEqual(fichas, ["u"])

    def test_una_pagina_de_antes_sin_clave_no_lanza_dos_busquedas(self):
        import threading
        from buscatron import web
        suelta, llamadas = threading.Event(), []
        def busca(c):
            llamadas.append(1)
            suelta.wait(5)
            return {"resultados": []}
        with mock.patch.object(web, "busca", busca), mock.patch.object(web.progreso, "tarea", mock.MagicMock()):
            a = web.lanza_busqueda({"q": "titan", "asincrono": True})
            b = web.lanza_busqueda({"q": "titan", "asincrono": True})
            time.sleep(0.3)
            suelta.set()
            time.sleep(0.3)
        self.assertEqual((a, len(llamadas)), (b, 1))

    def test_teclados_y_monopatines_no_son_webs_de_juegos(self):
        for tienda, sale in (("keyboardshop.es", False), ("skateboard.es", False), ("gamerzone.es", False), ("juegosdemesa.es", True),
                             ("ludonauta-tienda.es", True)):
            self.assertEqual(motor._parece_juego_web({"titulo": "Vantage", "url": f"https://{tienda}/p", "tienda": tienda}), sale, tienda)

    def test_telegram_no_para_la_revision_si_pide_minutos(self):
        from buscatron import notifica
        import io
        import urllib.error
        esperas = []
        llamadas = []

        class R:
            def __enter__(self): return self
            def __exit__(self, *a): return False
            def read(self): return b'{"ok": true}'

        def abre(req, timeout=0):
            llamadas.append(1)
            if len(llamadas) == 2:
                raise urllib.error.HTTPError("u", 429, "Too Many", {}, io.BytesIO(b'{"parameters": {"retry_after": 600}}'))
            return R()
        with mock.patch.object(notifica.urllib.request, "urlopen", abre), mock.patch.object(notifica.time, "sleep", esperas.append):
            notifica.telegram("a" * 3990 + chr(10) * 2 + "b" * 100, {"telegram_token": "k", "telegram_chat": "1"})     # el principio llegó: cuenta como enviado (v0.25.56)
        self.assertEqual(esperas, [])


class QuintaRevision(RevisionIndependiente):
    """v0.25.49: lo que encontró la revisión de código de v0.25.48."""

    def test_un_aviso_sin_enviar_que_sigue_valiendo_se_reenvia(self):
        sid, seg = self._vig(pmax="")
        seg["pmax"], seg["canales"] = None, "app,telegram"
        self._precio(sid, 0, 30, agotado=1)                           # antes del aviso, agotado
        self._precio(sid, 5, 30)                                      # y luego ya con stock: hoy no saldría como nuevo
        self._pon_aviso(sid, 30, "vuelve a estar disponible a 30,00 €", pendiente=1)
        n = _revisa_con(sid, seg, [{"url": "u", "tienda": "a.es", "titulo": "X", "precio": 30}], 100)
        self.assertEqual([x["url"] for x in n], ["u"])                # se vuelve a intentar enviar
        with mock.patch.object(seguimiento.notifica, "envia", return_value={"telegram": None}):
            seguimiento._envia_avisos(seg, n, 100)
        with bd.conecta() as c:
            self.assertEqual(c.execute("SELECT pendiente FROM avisos WHERE oculto=0").fetchone()[0], 0)    # ya enviado

    def test_si_falla_otra_vez_sigue_pendiente(self):
        sid, seg = self._vig()
        seg["canales"] = "app,telegram"
        n = _revisa_con(sid, seg, [{"url": "u", "tienda": "a.es", "titulo": "X", "precio": 30}], 100)
        with mock.patch.object(seguimiento.notifica, "envia", return_value={"telegram": "sin red"}):
            seguimiento._envia_avisos(seg, n, 100)
        with bd.conecta() as c:
            self.assertEqual(c.execute("SELECT pendiente FROM avisos").fetchone()[0], 1)

    def test_una_bajada_que_dura_un_mes_deja_de_ser_noticia(self):
        sid, seg = self._vig(pmax="", bajo_historico="20")
        seg["pmax"] = None
        dia = 86400
        for i in range(4):
            self._precio(sid, i, 40)
        self._pon_aviso(sid, 30, "un 25 % más barato que su precio habitual (40,00 €)", ts=10)
        for d in range(1, 41):                                        # 40 días a 30 €
            self._precio(sid, 10 + d * dia, 30)
        _revisa_con(sid, seg, [{"url": "u", "tienda": "a.es", "titulo": "X", "precio": 30}], 10 + 40 * dia + 100)
        self.assertIsNone(self._fila())                              # 30 € ya es su precio habitual

    def test_un_reintento_con_su_clave_no_relanza_una_busqueda_ya_hecha(self):
        from buscatron import web
        with web._cerrojo_trabajos:
            web.TRABAJOS["hecho"] = {"estado": "hecho", "ts": time.time(), "clave": "k9", "resp": {}}
        with mock.patch.object(web, "busca") as busca:
            r = web.lanza_busqueda({"q": "titan", "asincrono": True, "clave": "k9"})
        self.assertEqual(r["trabajo"], "hecho")
        busca.assert_not_called()
        with web._cerrojo_trabajos:
            web.TRABAJOS.pop("hecho", None)

    def test_webs_de_juegos_por_su_nombre(self):
        # v0.25.50: «dados» y «cartas» sueltos colaban webs que no son de juegos (cuidados, soldados, tarot)
        for tienda, sale in (("jocsdetaula.cat", True), ("cuidadosdelapiel.es", False), ("soldadosdeplomo.es", False)):
            self.assertEqual(motor._parece_juego_web({"titulo": "Vantage", "url": f"https://{tienda}/p", "tienda": tienda}), sale, tienda)

    def test_la_ficha_es_antes_para_lo_que_avisaria(self):
        sid, seg = self._vig()
        # cuatro ofertas con aviso que a su precio de hoy ya no avisarían (por encima de 39) y una que sí avisaría
        res = [{"url": f"v{i}", "tienda": "a.es", "titulo": "X", "precio": 45 + i} for i in range(4)]
        res.append({"url": "nueva", "tienda": "a.es", "titulo": "X", "precio": 35})
        with bd.conecta() as c:
            for i in range(4):
                c.execute("INSERT INTO avisos(seg_id,ts,tienda,titulo,url,precio,motivo,avisado) VALUES(?,1,'a.es','X',?,30,'cuesta',30)",
                          (sid, f"v{i}"))
        leidas = []
        with mock.patch.object(motor, "buscar", return_value=([dict(x) for x in res], {"a.es": {}})), \
             mock.patch.object(motor, "ficha", side_effect=lambda y, l: leidas.append(y["url"]) or {"idioma": None, "agotado": None, "preventa": None}):
            seguimiento.revisa(sid, enviar=False)
        self.assertEqual(leidas[0], "nueva")                          # lo que avisaría va antes que lo que ya tenía aviso
        self.assertEqual(len(leidas), seguimiento.FICHAS_POR_AVISO)


class SextaRevision(RevisionIndependiente):
    """v0.25.50: lo que encontró la revisión de código de v0.25.49."""

    def test_pasado_un_mes_sigue_si_hoy_avisaria(self):
        sid, seg = self._vig(pmax="", bajo_historico="20")
        seg["pmax"] = None
        dia = 86400
        for i in range(60):
            self._precio(sid, i, 40)                                  # meses a 40 €
        self._pon_aviso(sid, 30, "un 25 % más barato que su precio habitual (40,00 €)", ts=100)
        _revisa_con(sid, seg, [{"url": "u", "tienda": "a.es", "titulo": "X", "precio": 30}], 100 + 31 * dia)
        self.assertIsNotNone(self._fila())                            # hoy también avisaría: 30 frente a 40 de siempre

    def test_vuelve_a_estar_disponible_dura_un_mes(self):
        sid, seg = self._vig(pmax="")
        seg["pmax"] = None
        self._precio(sid, 0, 30, agotado=1)
        self._pon_aviso(sid, 30, "vuelve a estar disponible a 30,00 €", ts=10)
        self._precio(sid, 20, 30)
        _revisa_con(sid, seg, [{"url": "u", "tienda": "a.es", "titulo": "X", "precio": 30}], 10 + 29 * 86400)
        self.assertIsNotNone(self._fila())                            # dentro del mes, sigue
        _revisa_con(sid, seg, [{"url": "u", "tienda": "a.es", "titulo": "X", "precio": 30}], 10 + 31 * 86400)
        self.assertIsNone(self._fila())                               # pasado el mes ya no es noticia

    def test_un_reintento_no_cuenta_como_aviso_nuevo_y_sin_canal_se_cierra(self):
        sid, seg = self._vig()
        seg["canales"] = "app,telegram"
        self._pon_aviso(sid, 30, pendiente=1)
        with bd.conecta() as c:
            c.execute("INSERT INTO avisos(seg_id,ts,tienda,titulo,url,precio,motivo,avisado) VALUES(?,0,'a.es','X','u',30,'cuesta',30)", (sid,))
        n = _revisa_con(sid, seg, [{"url": "u", "tienda": "a.es", "titulo": "X", "precio": 30}], 100)
        self.assertEqual([x.get("_reenvio") for x in n], [True])
        seg["canales"] = "app"                                        # le quitas Telegram
        n = _revisa_con(sid, seg, [{"url": "u", "tienda": "a.es", "titulo": "X", "precio": 30}], 200)
        self.assertEqual(n, [])
        with bd.conecta() as c:
            self.assertEqual(c.execute("SELECT COUNT(*) FROM avisos WHERE pendiente=1").fetchone()[0], 0)

    def test_telegram_espera_como_mucho_dos_minutos_en_total(self):
        from buscatron import notifica
        import io
        import urllib.error
        esperas, llamadas = [], []

        class R:
            def __enter__(self): return self
            def __exit__(self, *a): return False
            def read(self): return b'{"ok": true}'

        def abre(req, timeout=0):
            llamadas.append(1)
            if len(llamadas) > 1:
                raise urllib.error.HTTPError("u", 429, "Too Many", {}, io.BytesIO(b'{"parameters": {"retry_after": 50}}'))
            return R()
        texto = (chr(10) * 2).join(c * 3990 for c in "abcd")         # cuatro trozos
        with mock.patch.object(notifica.urllib.request, "urlopen", abre), mock.patch.object(notifica.time, "sleep", esperas.append):
            notifica.telegram(texto, {"telegram_token": "k", "telegram_chat": "1"})     # el principio llegó: cuenta como enviado (v0.25.56)
        self.assertLessEqual(sum(esperas), 120)


class SeptimaRevision(RevisionIndependiente):
    """v0.25.51: lo que encontró la revisión de código de v0.25.50."""

    def test_el_primer_envio_falla_y_se_reintenta_ese_mismo_aviso(self):
        sid, seg = self._vig()
        seg["canales"] = "app,telegram"
        x = {"url": "u", "tienda": "a.es", "titulo": "X", "precio": 30}
        n = _revisa_con(sid, seg, [dict(x)], 100)
        self.assertEqual(len(seguimiento.solo_nuevos(n)), 1)          # el aviso nuevo
        with mock.patch.object(seguimiento.notifica, "envia", return_value={"telegram": "sin red"}):
            seguimiento._envia_avisos(seg, n, 100)
        for t in (200, 300):                                          # Telegram sigue caído
            n = _revisa_con(sid, seg, [dict(x)], t)
            self.assertEqual((len(n), len(seguimiento.solo_nuevos(n))), (1, 0))      # se reintenta, pero no es nuevo
            with mock.patch.object(seguimiento.notifica, "envia", return_value={"telegram": "sin red"}):
                seguimiento._envia_avisos(seg, n, t)
        with bd.conecta() as c:
            self.assertEqual(c.execute("SELECT COUNT(*), MIN(ts), MAX(pendiente) FROM avisos").fetchone()[:], (1, 100, 1))   # el mismo, desde el 1.º

    def test_webs_de_cartas_y_dados(self):
        for tienda, sale in (("mundocartas.es", True), ("tiendadados.es", True), ("cartas-magic.es", False),     # v0.25.55: por su nombre, no
                             ("cuidadosdelapiel.es", False), ("soldadosdeplomo.es", False)):
            self.assertEqual(motor._parece_juego_web({"titulo": "Vantage", "url": f"https://{tienda}/p", "tienda": tienda}), sale, tienda)

    def test_telegram_dos_minutos_de_reloj_tambien_lo_que_tardan_los_envios(self):
        from buscatron import notifica
        reloj = [0.0]

        def abre(req, timeout=0):
            reloj[0] += 20 if reloj[0] else 0                           # el primer trozo sale; los demás tardan 20 s y fallan
            if reloj[0] == 0:
                reloj[0] = 0.001

                class R:
                    def __enter__(self): return self
                    def __exit__(self, *a): return False
                    def read(self): return b'{"ok": true}'
                return R()
            raise OSError("tiempo agotado")
        texto = (chr(10) * 2).join(c * 3990 for c in "abcd")
        with mock.patch.object(notifica.urllib.request, "urlopen", abre), \
             mock.patch.object(notifica.time, "monotonic", lambda: reloj[0]), \
             mock.patch.object(notifica.time, "sleep", lambda t: reloj.__setitem__(0, reloj[0] + t)):
            notifica.telegram(texto, {"telegram_token": "k", "telegram_chat": "1"})     # el principio llegó: cuenta como enviado (v0.25.56)
        self.assertLessEqual(reloj[0], notifica.LIMITE_TELEGRAM + 20)


class OctavaRevision(RevisionIndependiente):
    """v0.25.52: lo que encontró la revisión de código de v0.25.51."""

    def test_lo_avisado_es_el_precio_con_el_que_te_llego(self):
        sid, seg = self._vig_tg()
        x = {"url": "u", "tienda": "a.es", "titulo": "X"}
        self._envia(seg, _revisa_con(sid, seg, [dict(x, precio=30)], 100), 100, ok=False)     # a 30: no llega
        self._envia(seg, _revisa_con(sid, seg, [dict(x, precio=20)], 200), 200, ok=True)      # a 20: te llega a 20
        self.assertEqual(tuple(self._fila())[:2], (20, 20))
        n = _revisa_con(sid, seg, [dict(x, precio=25)], 300)                                  # a 25: más caro que lo que te llegó
        self.assertEqual(n, [])

    def test_un_pendiente_que_ya_no_vale_deja_sitio_al_aviso_de_hoy(self):
        sid, seg = self._vig_tg()
        seg["pmax"], seg["bajo_historico"] = None, 20
        self._precio(sid, 0, 100)
        self._precio(sid, 1, 100)
        self._pon_aviso(sid, 70, "un 30 % más barato que su precio habitual (100,00 €)", ts=2, pendiente=1)
        self._precio(sid, 3, 100)
        self._precio(sid, 4, 100)
        # frente a lo de antes del aviso (2 precios) ya no vale; frente a lo de hoy (4 precios) sí: sale el aviso de hoy
        n = _revisa_con(sid, seg, [{"url": "u", "tienda": "a.es", "titulo": "X", "precio": 70}], 100)
        self.assertEqual([x.get("_reenvio") for x in n], [None])

    def test_un_pendiente_sin_canal_lee_su_ficha_al_final(self):
        sid, seg = self._vig()                                        # sin Telegram ni correo
        self._pon_aviso(sid, 30, pendiente=1)
        res = [{"url": "u", "tienda": "a.es", "titulo": "X", "precio": 45}, {"url": "nueva", "tienda": "a.es", "titulo": "X", "precio": 35}]
        leidas = []
        with mock.patch.object(motor, "buscar", return_value=([dict(x) for x in res], {"a.es": {}})), \
             mock.patch.object(motor, "ficha", side_effect=lambda y, l: leidas.append(y["url"]) or {"idioma": None, "agotado": None, "preventa": None}):
            seguimiento.revisa(sid, enviar=False)
        self.assertEqual(leidas, ["nueva", "u"])                      # lo nuevo, antes; el pendiente, con las plazas que quedan

    def test_telegram_corta_al_llegar_al_limite(self):
        from buscatron import notifica
        import io
        import urllib.error
        reloj, llamadas = [0.0], []

        def trozo(url, datos, queda):
            llamadas.append(1)
            if len(llamadas) == 1:
                return {"ok": True}
            raise urllib.error.HTTPError("u", 429, "Too Many", {}, io.BytesIO(b'{"parameters": {"retry_after": 70}}'))
        texto = (chr(10) * 2).join(c * 3990 for c in "ab")
        with mock.patch.object(notifica, "_envia_trozo", trozo), mock.patch.object(notifica.time, "monotonic", lambda: reloj[0]), \
             mock.patch.object(notifica.time, "sleep", lambda t: reloj.__setitem__(0, reloj[0] + t)):
            notifica.telegram(texto, {"telegram_token": "k", "telegram_chat": "1"})     # el principio llegó: cuenta como enviado (v0.25.56)
        self.assertEqual((reloj[0], len(llamadas)), (70, 3))          # una espera de 70 s; la segunda (140 s) ya no cabe

    def test_cada_envio_lleva_su_tiempo_limite(self):
        # v0.25.53: sin hilos aparte (un envío abandonado podía llegar igual y repetirse); el tiempo de urllib, lo que quede
        from buscatron import notifica
        visto = []

        class R:
            def __enter__(self): return self
            def __exit__(self, *a): return False
            def read(self): return b'{"ok": true}'
        with mock.patch.object(notifica.urllib.request, "urlopen", lambda req, timeout: visto.append(timeout) or R()):
            notifica._envia_trozo("https://api.telegram.org/x", b"", 7)
            notifica._envia_trozo("https://api.telegram.org/x", b"", 90)
        self.assertEqual(visto, [7, 20])

    def test_webs_de_cartas_y_dados_por_su_nombre(self):
        for tienda, sale in (("papelcartas.es", False), ("cuidadosdelapiel.es", False), ("dadosycubitos.es", True),
                             ("cartas-y-dados.es", True), ("lacasadelosdados.es", True)):
            self.assertEqual(bool(motor.JUEGO_WEB.search(tienda)), sale, tienda)



class NovenaRevision(RevisionIndependiente):
    """v0.25.53: lo que encontró la revisión de código de v0.25.52."""

    def test_sin_token_no_cuenta_como_que_te_llego(self):
        sid, seg = self._vig_tg()
        x = {"url": "u", "tienda": "a.es", "titulo": "X"}
        self._envia(seg, _revisa_con(sid, seg, [dict(x, precio=30)], 100), 100, ok=False)     # a 30: no llega
        n = _revisa_con(sid, seg, [dict(x, precio=20)], 200)                                  # reintento a 20…
        with mock.patch.object(seguimiento.notifica, "envia", return_value={"telegram": "falta el token o el chat de Telegram" + seguimiento.notifica.SIN_REINTENTO}):
            seguimiento._envia_avisos(seg, n, 200)                                            # …sin token: no llegó
        with bd.conecta() as c:
            self.assertEqual(c.execute("SELECT pendiente, avisado FROM avisos").fetchone()[:], (0, 30))   # no se reintenta, ni se da por avisado a 20

    def test_lo_resumido_en_y_n_productos_mas_no_cuenta_como_que_te_llego(self):
        sid, seg = self._vig_tg()
        res = [{"url": f"u{i}", "tienda": "a.es", "titulo": f"Juego {i} titan loco", "precio": 20 + i, "grupo": f"g{i}"} for i in range(12)]
        n = _revisa_con(sid, seg, res, 100)
        with mock.patch.object(seguimiento.notifica, "envia", return_value={"telegram": "sin red"}):
            seguimiento._envia_avisos(seg, n, 100)
        res = [dict(x, precio=x["precio"] - 5) for x in res]          # reintento, más baratos
        n = _revisa_con(sid, seg, res, 200)
        self._envia(seg, n, 200, ok=True)
        with bd.conecta() as c:
            avisados = sorted(r[0] for r in c.execute("SELECT avisado FROM avisos WHERE oculto=0"))
        self.assertEqual(avisados, sorted([15 + i for i in range(10)] + [30, 31]))   # los 10 del mensaje, a su precio; los 2 resumidos, no


class DecimaRevision(RevisionIndependiente):
    """v0.25.54: lo que encontró la revisión de código de v0.25.53."""

    def test_un_token_revocado_no_se_reintenta_para_siempre(self):
        sid, seg = self._vig_tg()
        n = _revisa_con(sid, seg, [{"url": "u", "tienda": "a.es", "titulo": "X", "precio": 30}], 100)
        with mock.patch.object(seguimiento.notifica, "envia", return_value={"telegram": "HTTP Error 401: Unauthorized" + seguimiento.notifica.SIN_REINTENTO}):
            seguimiento._envia_avisos(seg, n, 100)
        with bd.conecta() as c:
            self.assertEqual(c.execute("SELECT pendiente FROM avisos").fetchone()[0], 0)
        from buscatron import notifica
        import io
        import smtplib
        import urllib.error
        http = lambda c: urllib.error.HTTPError("u", c, "x", {}, io.BytesIO(b""))      # noqa: E731
        casos = ((http(400), True), (http(401), True), (http(403), True), (notifica.FaltaAjuste("falta el token o el chat de Telegram"), True), (ValueError("respuesta ilegible"), False),
                 (RuntimeError("Telegram rechazó el mensaje"), True), (http(429), False), (http(502), False), (OSError("timed out"), False),
                 (smtplib.SMTPAuthenticationError(535, b"5.7.8 Username and Password not accepted"), True),      # Gmail
                 (smtplib.SMTPResponseException(454, b"4.7.0 Temporary authentication failure"), False),          # pasajero
                 (smtplib.SMTPNotSupportedError("SMTP AUTH extension not supported by server."), True))
        for e, perm in casos:
            with mock.patch.object(notifica, "telegram", side_effect=e):
                r = notifica.envia(["telegram"], "a", "b")["telegram"]
            self.assertEqual(notifica.permanente(r), perm, repr(e))

    def test_te_llego_solo_lo_que_sale_en_el_mensaje(self):
        sid, seg = self._vig_tg()
        res = [{"url": f"u{i}", "tienda": f"t{i}.es", "titulo": "Titan loco", "precio": 30 + i, "grupo": "g"} for i in range(6)]
        n = _revisa_con(sid, seg, res, 100)
        with mock.patch.object(seguimiento.notifica, "envia", return_value={"telegram": "sin red"}):
            seguimiento._envia_avisos(seg, n, 100)
        res = [dict(x, precio=x["precio"] - 10) for x in res]         # reintento, todos más baratos
        self._envia(seg, _revisa_con(sid, seg, res, 200), 200, ok=True)
        with bd.conecta() as c:
            avisados = sorted(r[0] for r in c.execute("SELECT avisado FROM avisos WHERE oculto=0"))
        self.assertEqual(avisados, [20, 21, 22, 23, 34, 35])          # la oferta y las 3 que se nombran; las otras 2, no

    def test_cartas_y_dados_en_el_nombre_de_una_web(self):
        for tienda, sale in (("mundocartas.es", True), ("dadosycubitos.es", True), ("cartas-y-dados.es", True), ("lacasadelosdados.es", True),
                             ("lacasadecartas.es", True), ("cartasdeamor.com", False), ("tarot-cartas.es", False), ("papelcartas.es", False),
                             ("cuidadosdelapiel.es", False)):
            self.assertEqual(motor._parece_juego_web({"titulo": "Vantage", "url": f"https://{tienda}/p", "tienda": tienda}), sale, tienda)
        self.assertTrue(motor._parece_juego_web({"titulo": "Vantage", "url": "https://tienda.es/juegos-de-mesa/vantage", "tienda": "tienda.es"}))


class DuodecimaRevision(RevisionIndependiente):
    """v0.25.56: lo que encontró la revisión de código de v0.25.55."""

    def test_en_la_duda_se_reintenta(self):
        from buscatron import notifica
        import json
        import smtplib
        casos = ((smtplib.SMTPAuthenticationError(454, b"4.7.0 Temporary authentication failure"), False),
                 (smtplib.SMTPAuthenticationError(535, b"5.7.8 Username and Password not accepted"), True),
                 (json.JSONDecodeError("x", "<html>", 0), False),
                 (smtplib.SMTPDataError(550, b"5.4.5 Daily user sending quota exceeded"), False),
                 (smtplib.SMTPRecipientsRefused({"a@b.es": (550, b"5.1.1 user unknown")}), True))
        for e, perm in casos:
            self.assertEqual(notifica._definitivo(e), perm, repr(e))

    def test_si_te_llego_el_principio_cuenta_como_enviado(self):
        from buscatron import notifica
        import io
        import urllib.error
        llamadas = []

        def trozo(url, datos, queda):
            llamadas.append(1)
            if len(llamadas) == 1:
                return {"ok": True}
            raise urllib.error.HTTPError("u", 400, "Bad", {}, io.BytesIO(b""))
        with mock.patch.object(notifica, "_envia_trozo", trozo), mock.patch.object(notifica, "ajustes") as aj:
            aj.carga.return_value = {"telegram_token": "k", "telegram_chat": "1"}
            r = notifica.envia(["telegram"], "a", (chr(10) * 2).join(c * 3990 for c in "ab"))
        self.assertEqual(r, {"telegram": None})

    def test_mas_webs_de_juegos(self):
        for tienda, url, sale in (("devir-games.es", "https://devir-games.es/p", True), ("tienda-rol.es", "https://tienda-rol.es/p", True),
                                  ("x.es", "https://x.es/index.php?route=product&cat=juegos-de-mesa", True),
                                  ("control.es", "https://control.es/p", False), ("gamerzone.es", "https://gamerzone.es/p", False)):
            self.assertEqual(motor._parece_juego_web({"titulo": "Vantage", "url": url, "tienda": tienda}), sale, tienda)


class RevisionCompleta26(RevisionIndependiente):
    """v0.25.57: revisión del código completo del 26/12."""

    def test_el_turno_cuenta_al_hacer_la_peticion(self):
        from buscatron import ritmo
        tiendas.guarda([{"host": "t.es", "activa": True}])
        ritmo._bloqueadas[:] = [None, frozenset()]
        reloj, dormido = [1000.0], []
        with mock.patch.object(ritmo.time, "monotonic", lambda: reloj[0]), \
             mock.patch.object(ritmo.time, "sleep", lambda t: (dormido.append(t), reloj.__setitem__(0, reloj[0] + t))):
            ritmo._hecho.pop("t.es", None)
            ritmo.justo_antes("https://t.es/a")
            reloj[0] += 2                                             # otra página de la misma tienda, 2 s después (cola de Chrome)
            ritmo.justo_antes("https://t.es/b")
        self.assertEqual(dormido, [ritmo.INTERVALO - 2])

    def test_ninguna_peticion_a_una_tienda_solo_enlace_ni_por_redireccion(self):
        from buscatron import ritmo, fetch
        tiendas.guarda([{"host": "www.milanuncios.com", "activa": True, "manual": True}, {"host": "a.es", "activa": True}])
        ritmo._bloqueadas[:] = [None, frozenset()]
        with self.assertRaises(ritmo.Prohibida):
            ritmo.espera("https://www.milanuncios.com/x")
        with self.assertRaises(ritmo.Prohibida):
            ritmo.espera("https://bixoto.com/x")                     # de las que nunca se consultan
        h = fetch._Redirige()
        with mock.patch.object(ritmo, "espera") as esp, mock.patch.object(ritmo, "justo_antes"), \
             mock.patch.object(fetch.urllib.request.HTTPRedirectHandler, "redirect_request", return_value=None):
            h.redirect_request(None, None, 301, "", {}, "https://a.es/ficha")
        esp.assert_called_once_with("https://a.es/ficha")

    def test_un_5xx_no_borra_los_rechazos(self):
        motor._rechazos.clear()
        motor._rechazos["t.es"] = 1
        with mock.patch.object(motor, "_tienda_consulta", lambda *a: ("t.es", [], "su web no responde bien (error 503)")):
            motor._tienda_viva({"host": "t.es"}, "x", None, 1, False)
        self.assertEqual(motor._rechazos.get("t.es"), 1)
        with mock.patch.object(motor, "_tienda_consulta", lambda *a: ("t.es", [], motor.SIN_COINCIDENCIAS)):
            motor._tienda_viva({"host": "t.es"}, "x", None, 1, False)
        self.assertNotIn("t.es", motor._rechazos)

    def test_la_cola_de_chrome_no_es_la_tienda(self):
        with mock.patch.object(motor, "_tienda_viva", side_effect=TimeoutError("el navegador tenía demasiadas páginas pendientes")):
            h, items, err = motor._tienda_base({"host": "t.es"}, "x")
        self.assertEqual(err, motor.COLA_NAVEGADOR)
        self.assertFalse(motor.es_caida(err))

    def test_un_desconocido_no_queda_como_tu_chat(self):
        from buscatron import telegram_bot
        ajustes.guarda({"telegram_token": "k", "telegram_chat": "111"})
        respuestas = iter([{"result": [{"update_id": 1, "message": {"chat": {"id": 999}, "text": "hola"}}]}])

        def api(token, metodo, datos=None, timeout=20):
            if metodo == "getUpdates":
                try:
                    return next(respuestas)
                except StopIteration:
                    raise KeyboardInterrupt
            return {}
        telegram_bot.ultimo_chat = None
        with mock.patch.object(telegram_bot, "_api", api), mock.patch.object(telegram_bot.threading, "Thread") as hilo:
            with self.assertRaises(KeyboardInterrupt):
                telegram_bot._bucle()
        self.assertIsNone(telegram_bot.ultimo_chat)
        hilo.assert_not_called()

    def test_revisar_desde_telegram_respeta_los_captchas(self):
        from buscatron import telegram_bot
        vistas = []
        with mock.patch.object(telegram_bot.seguimiento, "lista", lambda: [{"id": 1, "nombre": "Uno", "activo": 1}]), \
             mock.patch.object(telegram_bot, "responde"), \
             mock.patch.object(telegram_bot.seguimiento, "revisa", lambda sid, **k: vistas.append(k) or {}):
            telegram_bot.revisar()
        self.assertEqual(vistas, [{"automatica": True}])

    def test_el_puerto_del_correo_mal_es_de_ajustes(self):
        from buscatron import notifica
        with self.assertRaises(notifica.FaltaAjuste):
            notifica.correo("a", "b", {"smtp_servidor": "s", "correo_destino": "d", "smtp_usuario": "", "smtp_clave": "", "smtp_puerto": "abc"})


class SegundaRevisionCompleta26(RevisionIndependiente):
    """v0.25.58: segunda revisión del código completo del 26/12."""

    def _chrome(self, goto=None, redirige=None):
        """Un Chrome de mentira: apunta las navegaciones (y adónde acaban, con «redirige») y guarda su filtro de rutas."""
        from buscatron import navegador
        import queue as _q
        visitas, filtro = [], []

        class Pag:
            url = "about:blank"

            def goto(self, url, **k):
                visitas.append(url)
                self.url = (redirige or {}).get(url, url)
                if goto:
                    goto(url)
                return mock.Mock(status=200)
            def wait_for_load_state(self, *a, **k): pass
            def wait_for_timeout(self, ms): pass
            def content(self): return "<html>bien</html>" * 400
            def close(self): pass

        class Ctx:
            pages = []
            def route(self, patron, f): filtro.append(f)
            def new_page(self): return Pag()
            def close(self): pass
        pw = mock.MagicMock()
        pw.__enter__.return_value.chromium.launch_persistent_context.return_value = Ctx()
        return navegador, _q, visitas, filtro, pw

    def test_chrome_no_lee_una_tienda_que_no_se_consulta_y_no_se_queda_en_ella(self):
        # v0.25.61: sin filtro de rutas (le quitaba la caché a Chrome y las redirecciones no pasan por él): se mira adónde acabó
        from buscatron import ritmo
        navegador, _q, visitas, filtro, pw = self._chrome(redirige={"https://b.es/": "https://www.dungeonmarvels.com/x"})
        tiendas.guarda([{"host": "dungeonmarvels.com", "bloqueo": {"desde": 1}, "activa": False}])
        ritmo._bloqueadas[:] = [None, frozenset()]
        with mock.patch("playwright.sync_api.sync_playwright", lambda: pw), mock.patch.object(ritmo, "justo_antes"):
            h = navegador._Hilo(False)
            h.start()
            h.listo.wait(5)
            r = []
            for u in ("https://a.es/", "https://b.es/"):
                sal, emp = _q.Queue(), threading.Event()
                h.cola.put((u, sal, 0, emp))
                r.append(sal.get(timeout=5))
            h.cola.put((None, None, 0, None))
            h.join(5)
        self.assertEqual(filtro, [])                                 # sin filtro: Chrome conserva su caché
        self.assertEqual(r[0][0], 200)
        self.assertIsInstance(r[1], ritmo.Prohibida)                 # acabó en una tienda que te bloqueó: no se lee
        self.assertEqual(visitas, ["https://a.es/", "about:blank", "https://b.es/", "about:blank"])   # y no se queda en ella

    def test_si_chrome_muere_la_cola_se_entera(self):
        from buscatron import navegador
        import queue as _q
        h = navegador._Hilo(False)
        sal, emp = _q.Queue(), threading.Event()
        h.cola.put(("https://a.es/", sal, 0, emp))
        with mock.patch("playwright.sync_api.sync_playwright", side_effect=RuntimeError("no arranca")):
            h.run()
        self.assertTrue(emp.is_set())
        self.assertIsInstance(sal.get_nowait(), RuntimeError)

    def test_una_ficha_usa_el_chrome_que_haya(self):
        from buscatron import navegador
        vivo = mock.Mock(visible=True, error=None)
        vivo.is_alive.return_value = True
        vivo.listo.wait.return_value = True
        puesto = []
        vivo.cola.put.side_effect = lambda item: (puesto.append(item), item[3].set(), item[1].put((200, "<html>ok</html>" * 400)))
        with mock.patch.object(navegador, "_hilo", vivo), mock.patch.object(navegador.ritmo, "espera"):
            navegador.get("https://a.es/f", visible=None)
        self.assertEqual(len(puesto), 1)                             # no se cerró la ventana visible para abrir una invisible

    def test_el_captcha_no_se_reintenta_en_una_revision_automatica_ni_repite_la_lectura_directa(self):
        tiendas.guarda([{"host": "a.es", "activa": True, "plantilla": "https://a.es/?q={q}", "tipo": "tienda"}])
        ajustes.guarda({"navegador_visible": True, "usar_navegador": True, "captchas": {}})
        vistas = []

        def tienda(t, consulta, nav=None, paginas=1):
            vistas.append((dict(nav or {}), t.get("js")))
            return t["host"], [], motor.DESAFIO
        with mock.patch.object(motor, "_tienda", tienda), mock.patch.object(motor.navegador, "disponible", lambda: True):
            motor.buscar("x", seg_id=1, automatica=True)
            self.assertEqual(len(vistas), 1)                          # automática: sin ventana
            motor.buscar("x")                                         # tu búsqueda: la ventana, directa a Chrome
        self.assertEqual(vistas[-1], ({"visible": True}, True))

    def test_el_repaso_cuenta_los_rechazos_y_no_va_tras_uno(self):
        motor._rechazos.clear()
        motor._caidas.clear()
        with mock.patch.object(motor.fetch, "get", return_value=(429, "")), mock.patch.object(motor.time, "sleep"):
            motor._repaso({"host": "www.amazon.es"}, "https://www.amazon.es/s?k={q}", "x", None)
        self.assertGreater(motor.caida_hasta("www.amazon.es"), time.time())
        motor._caidas.clear()
        motor._rechazos.clear()

    def test_una_tienda_que_te_bloqueo_no_se_quita_de_la_lista(self):
        from buscatron import web
        tiendas.guarda([{"host": "dungeonmarvels.com", "bloqueo": {"desde": 1}, "activa": False}])
        with self.assertRaises(ValueError):
            web.Handler._cambia_tiendas(web.Handler.__new__(web.Handler), {"borrar": "dungeonmarvels.com"})
        self.assertTrue(any(t["host"] == "dungeonmarvels.com" for t in tiendas.carga()))

    def test_detectar_chat_no_adivina_entre_varios(self):
        from buscatron import notifica, telegram_bot
        telegram_bot.ultimo_chat = "999"
        telegram_bot.chats_sin_configurar.clear()
        telegram_bot.chats_sin_configurar.update({"111": time.time(), "999": time.time()})
        with self.assertRaises(ValueError):
            notifica.detectar_chat({"telegram_token": "k"})
        telegram_bot.chats_sin_configurar.clear()
        telegram_bot.chats_sin_configurar["111"] = time.time()
        telegram_bot.ultimo_chat = "111"
        self.assertEqual(notifica.detectar_chat({"telegram_token": "k"}), "111")
        telegram_bot.ultimo_chat = None


class TerceraRevisionCompleta26(RevisionIndependiente):
    """v0.25.59: tercera revisión del código completo del 26/12."""

    def test_una_tienda_leida_a_medias_no_pierde_sus_avisos(self):
        sid, seg = self._vig()
        self._pon_aviso(sid, 30)
        seguimiento.limpia_avisos(sid, [], {"a.es": {"encontrados": 3, "error": None, "parcial": True}})     # la página 2 falló
        self.assertIsNotNone(self._fila())
        seguimiento.limpia_avisos(sid, [], {"a.es": {"encontrados": 3, "error": None}})                      # leída entera: ya no está
        self.assertIsNone(self._fila())

    def test_la_pagina_2_que_falla_deja_el_listado_a_medias(self):
        html1 = '<a href="https://t.es/p1">Vantage uno</a><span>10,00 €</span><a href="https://t.es/?q=vantage&page=2">Siguiente</a>'
        respuestas = iter([(200, html1), (503, "")])
        motor._hilo_rechazo.parcial = False
        with mock.patch.object(motor.time, "sleep"):
            items, err = motor._intenta({"host": "t.es", "plantilla": "https://t.es/?q={q}"}, "vantage", lambda u: next(respuestas), paginas=2)
        self.assertTrue(items)
        self.assertTrue(motor._hilo_rechazo.parcial)

    def test_el_repaso_no_va_si_la_principal_no_se_consulto(self):
        with mock.patch.object(motor, "_tienda_base", lambda *a: ("www.amazon.es", [], motor.COLA_NAVEGADOR)), \
             mock.patch.object(motor, "_repaso", side_effect=AssertionError("no debía pedirse")):
            h, items, err = motor._tienda({"host": "www.amazon.es"}, "x")
        self.assertEqual(err, motor.COLA_NAVEGADOR)

    def test_una_tienda_lenta_no_acaba_bloqueada(self):
        motor._rechazos.clear()
        motor._caidas.clear()
        tiendas.guarda([{"host": "t.es", "activa": True}])
        motor.marca_caida("t.es")
        motor.marca_caida("t.es")                                     # dos veces sin responder…
        motor.registra_rechazo("t.es", "pide esperar (error 429)")   # …y un 429
        self.assertFalse(any(t.get("bloqueo") for t in tiendas.carga()))
        motor._caidas.clear()

    def test_una_ficha_con_captcha_lo_apunta_y_no_se_insiste(self):
        ajustes.guarda({"captchas": {}})
        t = {"host": "t.es", "js": True}
        with mock.patch.object(motor.navegador, "disponible", lambda: True), \
             mock.patch.object(motor.navegador, "get", side_effect=motor.navegador.Desafio("captcha")):
            motor.ficha({"url": "https://t.es/a", "tienda": "t.es"}, [t])
        self.assertIn("t.es", motor._captchas())
        with mock.patch.object(motor.navegador, "get", side_effect=AssertionError("no debía pedirse")):
            motor.ficha({"url": "https://t.es/b", "tienda": "t.es"}, [t])
        ajustes.guarda({"captchas": {}})

    def test_los_10_minutos_cuentan_desde_que_acaba(self):
        from buscatron import programador
        with mock.patch.object(programador, "_ultima_revision", [0.0]), mock.patch.object(programador, "_hilo", [None]), \
             mock.patch.object(seguimiento, "_fin_revision", [time.time() - 60]), \
             mock.patch.object(seguimiento, "pendientes", lambda ahora=None: [1]), mock.patch.object(seguimiento, "lista", lambda: [{"id": 1, "ultima": 0}]):
            self.assertIsNone(programador.vigiladas())               # acabó hace 1 min: espera

    def test_una_web_ajena_no_puede_leer_la_api(self):
        from buscatron import web
        h = web.Handler.__new__(web.Handler)
        for host, ajeno in (("127.0.0.1:8790", False), ("localhost:8790", False), ("192.168.0.28:8790", False), ("evil.com:8790", True),
                            ("[::1]:8790", False)):
            h.headers = {"Host": host}
            self.assertEqual(h._host_ajeno(), ajeno, host)

    def test_detectar_chat_sin_mensajes_recientes_no_adivina(self):
        from buscatron import notifica, telegram_bot
        telegram_bot.ultimo_chat = "999"
        telegram_bot.chats_sin_configurar.clear()
        telegram_bot.chats_sin_configurar["999"] = time.time() - 3600       # un desconocido, hace una hora
        with self.assertRaises(ValueError):
            notifica.detectar_chat({"telegram_token": "k"})
        telegram_bot.chats_sin_configurar.clear()
        telegram_bot.ultimo_chat = "555"                                   # ya configurado: el bot solo atiende a tu chat
        self.assertEqual(notifica.detectar_chat({"telegram_token": "k", "telegram_chat": "555"}), "555")
        telegram_bot.ultimo_chat = None

    def test_tres_rechazos_siguen_bloqueando(self):
        motor._rechazos.clear()
        motor._caidas.clear()
        tiendas.guarda([{"host": "t.es", "activa": True}])
        for _ in range(motor.BLOQUEO_FALLOS):
            motor._espera_rechazo("t.es")
        self.assertTrue(any(t.get("bloqueo") for t in tiendas.carga()))
        motor._caidas.clear()
        motor._rechazos.clear()


class CuartaRevisionCompleta26(RevisionIndependiente):
    """v0.25.60: cuarta revisión del código completo del 26/12."""

    def _filas(self):
        with bd.conecta() as c:
            return [dict(r) for r in c.execute("SELECT url, precio, oculto FROM avisos ORDER BY id")]

    def test_el_mismo_producto_con_otro_enlace_no_se_reavisa(self):
        sid, seg = self._vig()
        ahora = time.time()
        self._pon_aviso(sid, 30, ts=ahora - 3600)                                     # te llegó con el enlace «u»
        nuevos = _revisa_con(sid, seg, [{"url": "u2", "tienda": "a.es", "titulo": "X", "precio": 30}], ahora)
        self.assertEqual(seguimiento.solo_nuevos(nuevos), [])                         # ahora sale con «u2»: no es nuevo
        self.assertEqual(self._filas(), [{"url": "u2", "precio": 30, "oculto": 0}])   # el aviso sigue, con su enlace de ahora

    def test_un_listado_cortado_retira_el_aviso_sin_olvidarlo(self):
        sid, seg = self._vig()
        ahora = time.time()
        self._pon_aviso(sid, 30, ts=ahora - 3600)
        seguimiento.limpia_avisos(sid, [], {"a.es": {"encontrados": 5, "error": None, "cortado": True}})   # quedaban páginas
        self.assertIsNone(self._fila())                                               # deja de verse…
        self.assertEqual(self._filas()[0]["oculto"], 2)                               # …pero recuerda que te llegó
        nuevos = _revisa_con(sid, seg, [{"url": "u", "tienda": "a.es", "titulo": "X", "precio": 30}], ahora)
        self.assertEqual(seguimiento.solo_nuevos(nuevos), [])                         # vuelve igual: sin mandártelo
        self.assertIsNotNone(self._fila())                                            # y reaparece
        seguimiento.limpia_avisos(sid, [], {"a.es": {"encontrados": 5, "error": None}})   # listado entero sin él: se quita
        self.assertEqual(self._filas(), [])

    def test_una_ficha_que_falla_conserva_el_stock_reciente(self):
        x, lista = {"url": "https://t.es/p", "tienda": "t.es"}, [{"host": "t.es"}]
        for leida, agotado in ((time.time() - 3600, True), (time.time() - 72 * 3600, None)):
            with bd.conecta() as c:
                c.execute("INSERT OR REPLACE INTO fichas(url, idioma, agotado, preventa, ts, leida) VALUES(?,?,1,0,?,?)",
                          (x["url"], "es", time.time() - 7 * 3600, leida))
            with mock.patch.object(motor.fetch, "get", side_effect=OSError("timeout")):
                self.assertEqual(motor.ficha(x, lista)["agotado"], agotado)
            self.assertEqual(motor.ficha(x, lista)["agotado"], agotado)               # y lo guardado dice lo mismo

    def test_en_chrome_un_rechazo_no_es_un_captcha(self):
        from buscatron import navegador
        self.assertFalse(navegador.desafio(403, "<html><body>Access Denied</body></html>"))
        self.assertFalse(navegador.desafio(429, "<html><body>Too many requests</body></html>"))
        self.assertTrue(navegador.desafio(403, "<html><title>Just a moment...</title></html>"))
        self.assertTrue(navegador.desafio(200, "<html>Introduce el captcha para continuar</html>"))

    def test_un_captcha_en_la_pagina_2_se_apunta(self):
        ajustes.guarda({"captchas": {}})
        html1 = '<a href="https://t.es/p1">Vantage uno</a><span>10,00 €</span><a href="https://t.es/?q=vantage&page=2">Siguiente</a>'
        llamadas = []

        def get(u):
            llamadas.append(u)
            if len(llamadas) > 1:
                raise motor.navegador.Desafio("captcha")
            return 200, html1
        motor._hilo_rechazo.hubo = False
        with mock.patch.object(motor.time, "sleep"):
            items, err = motor._intenta({"host": "t.es", "plantilla": "https://t.es/?q={q}"}, "vantage", get, paginas=2)
        self.assertTrue(items)
        self.assertIn("t.es", motor._captchas())
        self.assertTrue(motor._hilo_rechazo.hubo)                                     # y no se olvida al leer la página 1
        ajustes.guarda({"captchas": {}})

    def test_un_listado_con_paginas_sin_leer_queda_cortado(self):
        html1 = '<a href="https://t.es/p1">Vantage uno</a><span>10,00 €</span><a href="https://t.es/?q=vantage&page=2">Siguiente</a>'
        motor._hilo_rechazo.cortado = False
        motor._intenta({"host": "t.es", "plantilla": "https://t.es/?q={q}"}, "vantage", lambda u: (200, html1), paginas=1)
        self.assertTrue(motor._hilo_rechazo.cortado)

    def test_el_repaso_con_una_pagina_rara_no_tira_la_busqueda(self):
        with mock.patch.object(motor.fetch, "get", return_value=(200, "<html>raro</html>")), mock.patch.object(motor.time, "sleep"), \
             mock.patch.object(motor.extract, "analiza", side_effect=ValueError("raro")):
            self.assertIsNone(motor._repaso({"host": "www.amazon.es"}, "https://www.amazon.es/s?k={q}", "x", None))

    def test_la_ventana_de_los_captchas_se_cierra_al_acabar(self):
        from buscatron import navegador
        tiendas.guarda([{"host": "a.es", "activa": True, "plantilla": "https://a.es/?q={q}", "tipo": "tienda"}])
        ajustes.guarda({"navegador_visible": True, "usar_navegador": True, "captchas": {}})
        with mock.patch.object(motor, "_tienda", lambda t, *a: (t["host"], [], motor.DESAFIO)), \
             mock.patch.object(motor.navegador, "disponible", lambda: True), mock.patch.object(navegador, "cierra_ventana") as cierra:
            motor.buscar("x")
        cierra.assert_called_once()
        vivo = mock.Mock(visible=True)
        vivo.is_alive.return_value = True
        with mock.patch.object(navegador, "_hilo", vivo):
            navegador.cierra_ventana()
            self.assertIsNone(navegador._hilo)
        vivo.cola.put.assert_called_once_with((None, None, 0, None))

    def test_no_se_lanza_una_automatica_con_otra_en_marcha(self):
        from buscatron import programador
        with mock.patch.object(programador, "_ultima_revision", [0.0]), mock.patch.object(programador, "_hilo", [None]), \
             mock.patch.object(seguimiento, "_fin_revision", [0.0]), mock.patch.object(seguimiento, "_en_curso", {7: time.time()}), \
             mock.patch.object(seguimiento, "pendientes", lambda ahora=None: [1]), mock.patch.object(seguimiento, "lista", lambda: [{"id": 1, "ultima": 0}]):
            self.assertIsNone(programador.vigiladas())

    def test_detectar_chat_sin_el_bot_solo_mensajes_recientes(self):
        import io
        import json as _json
        from buscatron import notifica, telegram_bot

        def respuesta(fecha):
            r = mock.MagicMock()
            r.__enter__.return_value = io.BytesIO(_json.dumps({"result": [{"message": {"chat": {"id": 42}, "date": fecha}}]}).encode())
            return r
        telegram_bot.ultimo_chat, telegram_bot.escuchando = None, None
        telegram_bot.chats_sin_configurar.clear()
        with mock.patch.object(notifica.urllib.request, "urlopen", return_value=respuesta(time.time() - 10 * 3600)):
            with self.assertRaises(ValueError):                                       # de hace 10 h: puede ser de otro
                notifica.detectar_chat({"telegram_token": "k"})
        with mock.patch.object(notifica.urllib.request, "urlopen", return_value=respuesta(time.time() - 60)):
            self.assertEqual(notifica.detectar_chat({"telegram_token": "k"}), "42")

    def test_dos_revisar_seguidos_no_revisan_dos_veces(self):
        from buscatron import telegram_bot
        dicho = []
        telegram_bot._revisando.acquire()
        try:
            with mock.patch.object(telegram_bot, "responde", dicho.append), \
                 mock.patch.object(telegram_bot.seguimiento, "lista", lambda: [{"id": 1, "activo": 1, "nombre": "x"}]), \
                 mock.patch.object(telegram_bot.seguimiento, "revisa", side_effect=AssertionError("no debía revisar")):
                telegram_bot.revisar()
        finally:
            telegram_bot._revisando.release()
        self.assertIn("Ya estoy revisando", dicho[-1])


class QuintaRevisionCompleta26(RevisionIndependiente):
    """v0.25.61: quinta revisión del código completo del 26/12."""

    def test_el_repaso_con_mas_paginas_queda_cortado(self):
        # v0.25.62: solo el repaso (protege lo que vino de él), no todo el listado de la tienda
        motor._hilo_rechazo.cortado = motor._hilo_rechazo.repaso_cortado = False
        juego = {"titulo": "Eternal Decks juego de mesa", "url": "https://www.amazon.es/dp/X", "precio": 30}
        with mock.patch.object(motor.fetch, "get", return_value=(200, "<html></html>")), mock.patch.object(motor.time, "sleep"), \
             mock.patch.object(motor.extract, "analiza", return_value=([juego], "https://www.amazon.es/s?k=x&page=2")):
            r = motor._repaso({"host": "www.amazon.es"}, "https://www.amazon.es/s?k={q}", "x", None)
        self.assertTrue(motor._hilo_rechazo.repaso_cortado)
        self.assertFalse(motor._hilo_rechazo.cortado)
        self.assertTrue(r[0]["repaso"])

    def test_las_marcas_no_se_heredan_de_la_tienda_anterior(self):
        motor._hilo_rechazo.parcial = motor._hilo_rechazo.cortado = True
        with mock.patch.object(motor, "_tienda_base", lambda *a: ("t.es", [], "no responde")):
            motor._tienda({"host": "t.es"}, "x")
        self.assertFalse(motor._hilo_rechazo.parcial or motor._hilo_rechazo.cortado)

    def test_una_ficha_que_no_se_puede_pedir_usa_lo_que_dijo_hace_poco(self):
        x = {"url": "https://t.es/p", "tienda": "t.es"}
        with bd.conecta() as c:
            c.execute("INSERT OR REPLACE INTO fichas(url, idioma, agotado, preventa, ts, leida) VALUES(?,?,1,0,?,?)",
                      (x["url"], "es", time.time() - 7 * 3600, time.time() - 3600))
        with mock.patch.object(motor, "_ficha_permitida", lambda t, x: False), \
             mock.patch.object(motor.fetch, "get", side_effect=AssertionError("no debía pedirse")):
            self.assertTrue(motor.ficha(x, [{"host": "t.es"}])["agotado"])

    def test_detectar_chat_usa_la_hora_del_mensaje(self):
        from buscatron import notifica, telegram_bot
        telegram_bot.chats_sin_configurar.clear()
        telegram_bot.ultimo_chat, telegram_bot.escuchando = None, "k"
        mensaje = {"update_id": 1, "message": {"chat": {"id": 77}, "date": time.time() - 10 * 3600, "text": "hola"}}
        llamadas = []

        def api(token, metodo, datos=None, timeout=20):
            llamadas.append(metodo)
            if metodo == "getUpdates" and llamadas.count("getUpdates") > 1:
                raise SystemExit                                   # corta el bucle tras la primera tanda
            return {"result": [mensaje]} if metodo == "getUpdates" else {}
        with mock.patch.object(telegram_bot.ajustes, "carga", lambda: {"telegram_token": "k", "telegram_chat": ""}), \
             mock.patch.object(telegram_bot, "_api", api):
            with self.assertRaises(SystemExit):
                telegram_bot._bucle()
        with self.assertRaises(ValueError):                         # de hace 10 h: no se guarda como tuyo
            notifica.detectar_chat({"telegram_token": "k"})
        telegram_bot.chats_sin_configurar.clear()
        telegram_bot.ultimo_chat = telegram_bot.escuchando = None

    def test_una_orden_atrasada_no_se_hace(self):
        from buscatron import telegram_bot
        mensaje = {"update_id": 1, "message": {"chat": {"id": 5}, "date": time.time() - 3 * 3600, "text": "/revisar"}}
        dicho, n = [], [0]

        def api(token, metodo, datos=None, timeout=20):
            if metodo == "getUpdates":
                n[0] += 1
                if n[0] > 1:
                    raise SystemExit
                return {"result": [mensaje]}
            return {}
        with mock.patch.object(telegram_bot.ajustes, "carga", lambda: {"telegram_token": "k", "telegram_chat": "5"}), \
             mock.patch.object(telegram_bot, "_api", api), mock.patch.object(telegram_bot, "responde", dicho.append), \
             mock.patch.object(telegram_bot, "atiende", side_effect=AssertionError("no debía hacerla")), \
             mock.patch.object(telegram_bot.threading, "Thread", lambda target, args, daemon: mock.Mock(start=lambda: target(*args))):
            with self.assertRaises(SystemExit):
                telegram_bot._bucle()
        self.assertIn("hace 3 h", dicho[0])
        telegram_bot.ultimo_chat = telegram_bot.escuchando = None

    def test_chrome_no_se_para_esperando_el_turno_de_una_tienda(self):
        from buscatron import ritmo
        navegador, _q, visitas, filtro, pw = SegundaRevisionCompleta26._chrome(self)
        faltas = {"https://a.es/2": [5, 0]}                          # a.es aún no tiene turno la primera vez

        def falta(u):
            return faltas[u].pop(0) if u in faltas and faltas[u] else 0
        with mock.patch("playwright.sync_api.sync_playwright", lambda: pw), mock.patch.object(ritmo, "justo_antes"), \
             mock.patch.object(ritmo, "falta", falta), mock.patch.object(ritmo, "comprueba_url"):
            h = navegador._Hilo(False)
            salidas = []
            for u in ("https://a.es/2", "https://b.es/"):
                sal, emp = _q.Queue(), threading.Event()
                h.cola.put((u, sal, 0, emp))
                salidas.append(sal)
            h.start()
            h.listo.wait(5)
            for sal in salidas:
                sal.get(timeout=5)
            h.cola.put((None, None, 0, None))
            h.join(5)
        self.assertEqual([v for v in visitas if v != "about:blank"], ["https://b.es/", "https://a.es/2"])   # b.es pasó antes

    def test_lo_que_llega_tarde_a_un_chrome_que_se_cierra_va_al_nuevo(self):
        from buscatron import navegador
        viejo = mock.Mock(visible=True, error=None, a_proposito=True)
        viejo.is_alive.return_value = True
        viejo.listo.wait.return_value = True
        # se cierra para quitar la ventana (cierra_ventana deja _hilo a None) y lo que tenía en cola recibe «Cerrado»
        viejo.cola.put.side_effect = lambda item: (item[3].set(), setattr(navegador, "_hilo", None),
                                                   item[1].put(navegador.Cerrado("el navegador se ha cerrado")))
        nuevo = mock.Mock(visible=False, error=None, a_proposito=False)
        nuevo.is_alive.return_value = True
        nuevo.listo.wait.return_value = True
        nuevo.cola.put.side_effect = lambda item: (item[3].set(), item[1].put((200, "<html>ok</html>" * 400)))
        hilos = iter([viejo, nuevo])
        with mock.patch.object(navegador, "_hilo", None), mock.patch.object(navegador, "_Hilo", lambda v: next(hilos)), \
             mock.patch.object(navegador.ritmo, "espera"):
            self.assertEqual(navegador.get("https://a.es/f", visible=True)[0], 200)


class SextaRevisionCompleta26(RevisionIndependiente):
    """v0.25.62: sexta revisión del código completo del 26/12."""

    def _filas(self):
        with bd.conecta() as c:
            return [dict(r) for r in c.execute("SELECT url, oculto FROM avisos ORDER BY id")]

    def test_lo_que_salio_agotado_en_un_listado_cortado_se_quita_y_al_volver_avisa(self):
        sid, seg = self._vig()
        ahora = time.time()
        self._pon_aviso(sid, 30, ts=ahora - 3600)
        with bd.conecta() as c:                           # el listado lo enseñó agotado (y la vigilada no quiere agotados)
            c.execute("INSERT INTO precios(ts,consulta,tienda,titulo,url,precio,agotado,seg_id,preventa) VALUES(?,'x','a.es','X','u',30,1,?,0)",
                      (ahora, sid))
        seguimiento.limpia_avisos(sid, [], {"a.es": {"encontrados": 5, "error": None, "cortado": True}}, ahora - 5)
        self.assertEqual(self._filas(), [])               # se quita: al volver con stock, es noticia
        self._pon_aviso(sid, 30, ts=ahora - 3600)
        seguimiento.limpia_avisos(sid, [], {"a.es": {"encontrados": 5, "error": None, "cortado": True}}, ahora + 5)
        self.assertEqual(self._filas()[0]["oculto"], 2)   # no salió (quizá en una página sin leer): solo se retira

    def test_el_repaso_cortado_solo_protege_lo_que_vino_del_repaso(self):
        sid, seg = self._vig()
        ahora = time.time()
        with bd.conecta() as c:
            for url, repaso in (("de-repaso", 1), ("del-listado", 0)):
                c.execute("INSERT INTO avisos(seg_id,ts,tienda,titulo,url,precio,motivo,repaso) VALUES(?,?,'a.es',?,?,30,'m',?)",
                          (sid, ahora - 3600, url, url, repaso))
        seguimiento.limpia_avisos(sid, [], {"a.es": {"encontrados": 5, "error": None, "repaso_cortado": True}}, ahora)
        self.assertEqual(self._filas(), [{"url": "de-repaso", "oculto": 2}])

    def test_el_vigilante_de_chrome_para_lo_prohibido_antes_de_pedirlo(self):
        from buscatron import navegador, ritmo
        sesion, enviado = mock.Mock(), []
        sesion.send.side_effect = lambda metodo, datos=None: enviado.append((metodo, datos))
        ctx = mock.Mock()
        ctx.new_cdp_session.return_value = sesion
        navegador._vigila(ctx, mock.Mock())
        self.assertEqual(enviado[0][1]["patterns"][0]["resourceType"], "Document")      # solo documentos: la caché sigue
        pausada = sesion.on.call_args[0][1]
        with mock.patch.object(ritmo, "comprueba_url", side_effect=lambda u: (_ for _ in ()).throw(ritmo.Prohibida("x")) if "mal" in u else None):
            pausada({"requestId": "1", "request": {"url": "https://mal.es/"}})
            pausada({"requestId": "2", "request": {"url": "https://bien.es/"}})
        self.assertEqual([m for m, _ in enviado[1:]], ["Fetch.failRequest", "Fetch.continueRequest"])

    def test_una_redireccion_prohibida_no_es_una_caida(self):
        from buscatron import ritmo
        motor._caidas.clear()
        with mock.patch.object(motor, "_tienda_viva", side_effect=ritmo.Prohibida("lleva a una tienda que BuscaTron no consulta")):
            h, items, err = motor._tienda_base({"host": "t.es"}, "x")
        self.assertEqual(err, motor.PROHIBIDA)
        self.assertFalse(motor.es_caida(err))
        self.assertEqual(motor.caida_hasta("t.es"), 0)

    def test_con_buscatron_en_marcha_una_orden_que_llega_tarde_si_se_hace(self):
        from buscatron import telegram_bot
        viejo = {"update_id": 1, "message": {"chat": {"id": 5}, "date": time.time() - 3600, "text": "/vigiladas"}}
        tandas, hechas = iter([[], [viejo]]), []

        def api(token, metodo, datos=None, timeout=20):
            if metodo == "getUpdates":
                try:
                    return {"result": next(tandas)}
                except StopIteration:
                    raise SystemExit
            return {}
        with mock.patch.object(telegram_bot.ajustes, "carga", lambda: {"telegram_token": "k", "telegram_chat": "5"}), \
             mock.patch.object(telegram_bot, "_api", api), mock.patch.object(telegram_bot, "atiende", hechas.append), \
             mock.patch.object(telegram_bot.threading, "Thread", lambda target, args, daemon: mock.Mock(start=lambda: target(*args))):
            with self.assertRaises(SystemExit):
                telegram_bot._bucle()
        self.assertEqual(hechas, ["/vigiladas"])          # no era de antes de arrancar (p. ej. un corte de red): se hace
        telegram_bot.ultimo_chat = telegram_bot.escuchando = None


class SeptimaRevisionCompleta26(RevisionIndependiente):
    """v0.25.63: séptima revisión del código completo del 26/12."""

    def _filas(self):
        with bd.conecta() as c:
            return [dict(r) for r in c.execute("SELECT url, oculto, repaso FROM avisos ORDER BY id")]

    def _post(self, ruta, c):
        from buscatron import web
        return web.Handler._post(web.Handler.__new__(web.Handler), ruta, c)

    def test_un_aviso_de_antes_sin_saber_su_origen_se_protege_y_se_apunta_al_salir(self):
        sid, seg = self._vig()
        ahora = time.time()
        with bd.conecta() as c:
            c.execute("INSERT INTO avisos(seg_id,ts,tienda,titulo,url,precio,motivo,repaso) VALUES(?,?,'a.es','X','u',30,?,NULL)",
                      (sid, ahora - 3600, "cuesta 30,00 €, por debajo de tu objetivo de 39,00 €"))
        seguimiento.limpia_avisos(sid, [], {"a.es": {"encontrados": 5, "error": None, "repaso_cortado": True}}, ahora)
        self.assertEqual(self._filas()[0]["oculto"], 2)                 # no se sabe si vino del repaso: se retira, no se borra
        _revisa_con(sid, seg, [{"url": "u", "tienda": "a.es", "titulo": "X", "precio": 30, "repaso": True}], ahora)
        self.assertEqual(self._filas()[0]["repaso"], 1)                 # al salir, se apunta de dónde vino

    def test_un_aviso_que_quitaste_no_se_borra_al_dejar_de_salir(self):
        sid, seg = self._vig()
        ahora = time.time()
        self._pon_aviso(sid, 30, ts=ahora - 3600)
        with bd.conecta() as c:
            c.execute("UPDATE avisos SET oculto=1")
        seguimiento.limpia_avisos(sid, [], {"a.es": {"encontrados": 5, "error": None}}, ahora)
        self.assertEqual(len(self._filas()), 1)                         # se recuerda: al volver, no se repite
        nuevos = _revisa_con(sid, seg, [{"url": "u", "tienda": "a.es", "titulo": "X", "precio": 30}], ahora)
        self.assertEqual(seguimiento.solo_nuevos(nuevos), [])

    def test_sin_direcciones_repetidas_y_el_nada_no_lo_tapa_un_404(self):
        pedidas = []

        def get(u):
            pedidas.append(u)
            if u.endswith("/"):
                return 200, "<html>portada</html>"
            return (200, "<html>sin productos</html>") if len(pedidas) == 2 else (404, "")
        with mock.patch.object(motor.descubre, "plantilla", lambda html, base: base.rstrip("/") + motor.cfg.PLANTILLAS[0]), \
             mock.patch.object(motor.time, "sleep"):
            items, err = motor._intenta({"host": "t.es"}, "vantage", get)
        self.assertEqual(len(pedidas), len(set(pedidas)))               # ninguna dirección dos veces
        self.assertTrue(err.startswith(motor.SIN_COINCIDENCIAS))        # su búsqueda funciona: «no tiene nada»

    def test_si_chrome_no_se_abre_no_es_la_tienda(self):
        motor._caidas.clear()
        with mock.patch.object(motor, "_tienda_viva", side_effect=RuntimeError("no se pudo abrir el navegador: perfil ocupado")):
            h, items, err = motor._tienda_base({"host": "t.es"}, "x")
        self.assertEqual(err, motor.SIN_NAVEGADOR)
        self.assertFalse(motor.es_caida(err))

    def test_el_vigilante_para_cualquier_cosa_de_una_web_que_no_se_consulta(self):
        from buscatron import navegador, ritmo
        tiendas.guarda([{"host": "dungeonmarvels.com", "bloqueo": {"desde": 1}, "activa": False}])
        ritmo._bloqueadas[:] = [None, frozenset()]
        pats = [p["urlPattern"] for p in navegador._patrones()]
        self.assertIn("*://dungeonmarvels.com/*", pats)
        self.assertIn("*://*.dungeonmarvels.com/*", pats)
        self.assertEqual(navegador._patrones()[0]["resourceType"], "Document")     # y todas las páginas

    def test_detectar_envio_respeta_el_captcha_y_cuenta_el_rechazo(self):
        tiendas.guarda([{"host": "t.es", "activa": True}])
        ajustes.guarda({"captchas": {"t.es": time.time()}})
        with mock.patch.object(motor.fetch, "get", side_effect=AssertionError("no debía pedirse")):
            with self.assertRaises(ValueError):
                self._post("/api/envio_detectar", {"host": "t.es"})
        ajustes.guarda({"captchas": {}})
        motor._rechazos.clear()
        with mock.patch.object(motor.fetch, "get", return_value=(403, "")), mock.patch.object(motor, "registra_rechazo") as rr:
            with self.assertRaises(ValueError):
                self._post("/api/envio_detectar", {"host": "t.es"})
        rr.assert_called_once()

    def test_mas_de_100_mensajes_atrasados_tampoco_se_hacen(self):
        from buscatron import telegram_bot
        viejo = lambda i, t: {"update_id": i, "message": {"chat": {"id": 5}, "date": time.time() - 3 * 3600, "text": t}}   # noqa: E731
        tandas = iter([[viejo(i, "hola") for i in range(100)], [viejo(100, "/revisar")]])
        dicho = []

        def api(token, metodo, datos=None, timeout=20):
            if metodo == "getUpdates":
                try:
                    return {"result": next(tandas)}
                except StopIteration:
                    raise SystemExit
            return {}
        with mock.patch.object(telegram_bot.ajustes, "carga", lambda: {"telegram_token": "k", "telegram_chat": "5"}), \
             mock.patch.object(telegram_bot, "_api", api), mock.patch.object(telegram_bot, "responde", dicho.append), \
             mock.patch.object(telegram_bot, "atiende", side_effect=AssertionError("no debía hacerla")), \
             mock.patch.object(telegram_bot.threading, "Thread", lambda target, args, daemon: mock.Mock(start=lambda: target(*args))):
            with self.assertRaises(SystemExit):
                telegram_bot._bucle()
        self.assertIn("/revisar", dicho[-1])
        telegram_bot.ultimo_chat = telegram_bot.escuchando = None


class OctavaRevisionCompleta27(RevisionIndependiente):
    """v0.25.64: octava revisión del código completo (27/12)."""

    def _filas(self):
        with bd.conecta() as c:
            return [dict(r) for r in c.execute("SELECT id, oculto FROM avisos ORDER BY id")]

    def test_el_aviso_que_sustituye_buscatron_no_es_uno_que_quitaste_tu(self):
        sid, seg = self._vig()
        ahora = time.time()
        self._pon_aviso(sid, 30, ts=ahora - 3600)
        with bd.conecta() as c:                                       # baja a 25: el nuevo sustituye al de 30
            self.assertTrue(seguimiento._apunta_aviso(c, sid, {"url": "u", "tienda": "a.es", "titulo": "X", "precio": 25}, ahora))
        self.assertEqual(self._filas()[0]["oculto"], 3)
        seguimiento.limpia_avisos(sid, [], {"a.es": {"encontrados": 5, "error": None}}, ahora)   # listado entero sin él
        self.assertEqual(self._filas(), [])                           # se va: al volver con stock, sí avisa
        self._pon_aviso(sid, 30, ts=ahora - 3600)
        with bd.conecta() as c:
            c.execute("UPDATE avisos SET oculto=1")                   # este sí lo quitaste tú
        seguimiento.limpia_avisos(sid, [], {"a.es": {"encontrados": 5, "error": None}}, ahora)
        self.assertEqual(len(self._filas()), 1)

    def test_una_direccion_generica_vacia_no_tapa_que_no_se_encontro_su_buscador(self):
        pedidas = []

        def get(u):
            pedidas.append(u)
            if u.endswith("/"):
                return 200, "<html>portada</html>"
            return (200, "<html>nada</html>") if len(pedidas) == 2 else (404, "")
        with mock.patch.object(motor.descubre, "plantilla", lambda html, base: None), mock.patch.object(motor.time, "sleep"):
            items, err = motor._intenta({"host": "t.es"}, "vantage", get)
        self.assertIn("(error 404)", err)

    def test_sin_buscador_chrome_lo_intenta_una_vez_y_no_en_cada_busqueda(self):
        motor._sin_chrome.clear()
        self.addCleanup(motor._sin_chrome.clear)
        con_chrome = []

        def intenta(t, consulta, get, *a):
            if get is not motor.fetch.get:
                con_chrome.append(1)
            return [], "no encuentra la página de búsqueda (error 404)"
        with mock.patch.object(motor, "_intenta", intenta):
            for _ in range(3):
                motor._tienda_consulta({"host": "t.es"}, "x", {"visible": False}, 1, False)
        self.assertEqual(len(con_chrome), 1)                          # la primera vez sí; luego, unos días sin repetirlo


class NovenaRevision27(RevisionIndependiente):
    """v0.25.65: novena revisión (lo cambiado en la v0.25.64)."""

    def test_solo_genericas_una_vacia_y_otra_404_no_se_encontro_su_buscador_en_cualquier_orden(self):
        # v0.25.66: sin el «eco» de la v0.25.65 (se confundía con cualquier página que llevara la búsqueda en un enlace)
        for vacia in (2, 3):
            pedidas = []

            def get(u):
                pedidas.append(u)
                if u.endswith("/"):
                    return 200, "<html>portada</html>"
                return (200, "<html>vantage, nada</html>") if len(pedidas) == vacia else (404, "")
            with mock.patch.object(motor.descubre, "plantilla", lambda html, base: None), mock.patch.object(motor.time, "sleep"):
                items, err = motor._intenta({"host": "t.es"}, "vantage", get)
            self.assertIn("(error 404)", err, vacia)

    def test_solo_genericas_todas_sin_productos_no_tiene_nada(self):
        with mock.patch.object(motor.descubre, "plantilla", lambda html, base: None), mock.patch.object(motor.time, "sleep"):
            items, err = motor._intenta({"host": "t.es"}, "vantage", lambda u: (200, "<html>nada</html>"))
        self.assertTrue(err.startswith(motor.SIN_COINCIDENCIAS))

    def test_un_fallo_pasajero_de_chrome_no_lo_aparta_tres_dias(self):
        motor._sin_chrome.clear()
        self.addCleanup(motor._sin_chrome.clear)

        def intenta(t, consulta, get, *a):
            if get is motor.fetch.get:
                return [], "no encuentra la página de búsqueda (error 404)"
            return [], "su web no responde bien (error 500)"
        with mock.patch.object(motor, "_intenta", intenta):
            motor._tienda_consulta({"host": "t.es"}, "x", {"visible": False}, 1, False)
        self.assertNotIn("t.es", motor._sin_chrome)


class DecimaRevision27(RevisionIndependiente):
    """v0.25.66: décima revisión (lo cambiado en la v0.25.65)."""

    def test_sin_buscador_y_chrome_sin_productos_se_pausa(self):
        motor._sin_chrome.clear()
        self.addCleanup(motor._sin_chrome.clear)

        def intenta(t, consulta, get, *a):
            return [], ("no encuentra la página de búsqueda (error 404)" if get is motor.fetch.get else motor.SIN_COINCIDENCIAS)
        with mock.patch.object(motor, "_intenta", intenta):
            motor._tienda_consulta({"host": "t.es"}, "x", {"visible": False}, 1, False)
        self.assertIn("t.es", motor._sin_chrome)                     # respuesta clara de Chrome: unos días sin repetirlo

    def test_fallos_seguidos(self):
        # v0.25.67: la espera tras un fallo no es una consulta, y un mismo corte (fallos a menos de 30 min) cuenta una vez
        f = lambda e, ts, n=0: {"error": e, "encontrados": n, "ts": ts}       # noqa: E731
        h = 3600
        self.assertEqual(motor._fallos_seguidos([f("su web no responde bien (error 500)", 10 * h), f("no se pudo conectar (timeout)", 8 * h),
                                                 f(None, 6 * h, 3), f("su web no responde bien (error 500)", 4 * h)]), 2)
        self.assertEqual(motor._fallos_seguidos([f("no responde; se volverá a probar dentro de 9 min", 10 * h),
                                                 f("no se pudo conectar (timeout)", 9 * h)]), 1)    # la espera ni cuenta ni corta
        self.assertEqual(motor._fallos_seguidos([f("su web no responde bien (error 500)", 10 * h - i * 180) for i in range(5)]), 1)
        self.assertEqual(motor._fallos_seguidos([f(motor.SIN_COINCIDENCIAS, 10 * h), f("su web no responde bien (error 500)", 9 * h)]), 0)

    def test_el_estado_trae_la_fecha_del_bloqueo(self):
        tiendas.guarda([{"host": "t.es", "activa": False, "bloqueo": {"desde": 1234.0}}, {"host": "u.es", "activa": True}])
        e = {x["host"]: x for x in motor.estado_tiendas()}
        self.assertEqual(e["t.es"]["bloqueo_desde"], 1234.0)
        self.assertIsNone(e["u.es"]["bloqueo_desde"])
        self.assertEqual(e["u.es"]["fallos_seguidos"], 0)


class DuodecimaRevision30(RevisionIndependiente):
    """v0.25.69: duodécima revisión (lo cambiado en la v0.25.64 a la v0.25.68)."""

    def test_genericas_vacias_y_un_500_dan_lo_mismo_en_cualquier_orden(self):
        for orden in ([200, 200, 200, 500], [500, 200, 200, 200]):
            it = iter(orden)

            def get(u):
                return (200, "<html>portada</html>") if u.endswith("/") else (next(it), "<html>nada</html>")
            with mock.patch.object(motor.descubre, "plantilla", lambda html, base: None), mock.patch.object(motor.time, "sleep"):
                items, err = motor._intenta({"host": "t.es"}, "vantage", get)
            self.assertTrue(err.startswith(motor.SIN_COINCIDENCIAS), (orden, err))

    def test_una_portada_con_404_no_es_que_no_tenga_buscador(self):
        motor._sin_chrome.clear()
        self.addCleanup(motor._sin_chrome.clear)
        con_chrome = []

        def intenta(t, consulta, get, *a):
            if get is not motor.fetch.get:
                con_chrome.append(1)
            return [], "su web no responde bien (error 404)"              # lo que da _candidatas si su portada no está
        with mock.patch.object(motor, "_intenta", intenta):
            for _ in range(2):
                motor._tienda_consulta({"host": "t.es"}, "x", {"visible": False}, 1, False)
        self.assertNotIn("t.es", motor._sin_chrome)
        self.assertEqual(len(con_chrome), 2)

    def test_la_espera_tras_un_fallo_no_se_apunta_como_consulta(self):
        motor.registra_estado({"t.es": {"brutos": 0, "error": motor.ESPERA_CAIDA + " dentro de 9 min"},
                               "u.es": {"brutos": 0, "error": "su web no responde bien (error 500)"}}, "x")
        with bd.conecta() as c:
            self.assertEqual([r["host"] for r in c.execute("SELECT host FROM estado_tiendas")], ["u.es"])

    def test_el_estado_no_cuenta_las_esperas_de_antes_y_dice_cuantas_respondio(self):
        tiendas.guarda([{"host": "t.es", "activa": True}, {"host": "u.es", "activa": True}])
        with bd.conecta() as c:
            c.executemany("INSERT INTO estado_tiendas(host, ts, consulta, encontrados, error) VALUES(?,?,?,?,?)", [
                ("t.es", 100, "x", 0, motor.SIN_COINCIDENCIAS), ("t.es", 200, "x", 0, "su web no responde bien (error 500)"),
                ("t.es", 300, "x", 0, motor.ESPERA_CAIDA + " dentro de 9 min"), ("t.es", 400, "x", 0, motor.ESPERA_CAIDA + " dentro de 1 h"),
                ("u.es", 100, "x", 3, ""), ("u.es", 200, "x", 0, "su web no responde bien (error 500)")])
        e = {x["host"]: x for x in motor.estado_tiendas()}
        self.assertEqual((e["t.es"]["consultas"], e["t.es"]["respondidas"]), (2, 1))
        self.assertEqual(e["t.es"]["ultimo_error"], "su web no responde bien (error 500)")    # no la espera
        self.assertEqual((e["u.es"]["consultas"], e["u.es"]["respondidas"], e["u.es"]["fallos_seguidos"]), (2, 1, 1))


class StockDePlayPlanet(RevisionIndependiente):
    """v0.25.71: Play Planet enseña en su listado lo agotado como si lo tuviera («The Hood», 1/1/2027); solo lo dice su ficha."""
    URL = "https://www.playplanetjuegos.com/tematicos/3240-marvel-champions-the-hood.html"
    FICHA = ('<meta property="og:title" content="Marvel Champions. The Hood"><meta property="product:price:amount" content="21.99">'
             '<link itemprop="availability" href="https://schema.org/InStock"/><button disabled>Añadir al carrito</button>'
             '<span id="product-availability"><i class="material-icons product-unavailable"></i>%s</span>')

    def _busca(self, mensaje):
        tiendas.guarda([{"host": "www.playplanetjuegos.com", "activa": True}])
        res = [{"url": self.URL, "precio": 21.99, "tienda": "www.playplanetjuegos.com", "agotado": False, "preventa": False, "titulo": "The Hood"}]
        with mock.patch.object(motor.fetch, "get", lambda u, **k: (200, self.FICHA % mensaje)):
            motor.corrige_stock(res, tiendas.carga())
        return res[0]["agotado"]

    def test_su_ficha_dice_que_no_queda(self):
        self.assertTrue(self._busca("No hay suficientes productos en stock"))

    def test_si_su_ficha_no_dice_nada_sigue_saliendo(self):
        self.assertFalse(self._busca(""))


class RevisionCompleta(RevisionIndependiente):
    """v0.25.72: revisión completa de la app del 1/1/2027."""
    REYES = "f:twilight imperium la profecia de los reyes"

    def test_el_objetivo_puesto_desde_una_tienda_vale_para_todas(self):
        sid = seguimiento.guarda({"consulta": "Twilight Imperium: La profecía de los reyes", "canales": "app"})
        motor.pon_objetivo("c:4o ampliacion imperium profecia reye twilight", "La Profecía de los Reyes, ampliación twilight imperium 4º edición", 75)
        objs = motor.objetivos()
        de = lambda titulo, grupo=self.REYES: motor.objetivo_para({"titulo": titulo, "grupo": grupo}, objs)       # noqa: E731
        self.assertEqual(de("La Profecía de los Reyes · Twilight Imperium 4"), 75)            # Atheneas lo llama de otra forma
        self.assertIsNone(de("Twilight Imperium: La Profecía de los Reyes - Inserto de Folded Space"))
        self.assertIsNone(de("Twilight Imperium: El Confín del Trueno", "f:twilight imperium el confin del trueno"))
        self.assertIsNone(de("La Profecía de los Reyes", "c:profecia reye"))                   # fuera de una vigilada, como siempre
        self.assertEqual(next(s for s in seguimiento.lista() if s["id"] == sid)["objetivo_juego"], 75)   # y su tarjeta lo dice

    def _tienda_que_cambio(self, nueva_html):
        t, pedidas = {"host": "t.es", "plantilla": "https://t.es/buscar?s={q}"}, []
        vieja = '<h1>Nada que buscar</h1><form method="get" action="//t.es/es/buscar"><input type="text" name="s"></form>'

        def get(u):
            pedidas.append(u)
            motor.fetch._hilo.ultima = (u, u if "/es/" in u else "https://t.es/es/buscar?s=0")
            return 200, nueva_html if "/es/" in u else vieja
        with mock.patch.object(motor.time, "sleep"):
            return t, pedidas, motor._intenta(t, "catan junior", get)

    def test_buscador_que_cambio_de_direccion(self):
        t, pedidas, (r, err) = self._tienda_que_cambio('<a href="/es/1-catan-junior.html">Catan Junior</a> 20,00 €')
        self.assertEqual((len(r), err, len(pedidas)), (1, None, 2))
        self.assertEqual(t["plantilla"], "https://t.es/es/buscar?s={q}")

    def test_la_direccion_nueva_se_recuerda_aunque_hoy_no_tenga_nada(self):
        t, pedidas, (r, err) = self._tienda_que_cambio("<p>Sin productos</p>")
        self.assertEqual((r, err, len(pedidas)), ([], motor.SIN_COINCIDENCIAS, 2))
        self.assertEqual(t["plantilla"], "https://t.es/es/buscar?s={q}")

    def test_una_redireccion_que_conserva_la_busqueda_no_es_un_cambio(self):
        motor.fetch._hilo.ultima = ("https://t.es/buscar?s=catan+junior", "https://www.t.es/buscar?s=catan%20junior")
        self.assertIsNone(motor._buscador_nuevo("https://t.es/buscar?s=catan+junior", "catan junior", '<form action="/es/b"><input name="s"></form>'))

    def test_comprobacion_humana_en_castellano_no_es_no_tiene_nada(self):
        h = "<html><head><title>Un momento…</title></head><body>Espere mientras se verifica su solicitud…</body></html>"
        with self.assertRaises(motor.navegador.Desafio):
            motor._intenta({"host": "t.es", "plantilla": "https://t.es/?s={q}"}, "catan", lambda u: (200, h))

    def test_pagina_siguiente_mal_escrita_por_la_tienda(self):
        h = '<link rel="next" href="https://t.es/es/buscar?s=catan?page=2"><a href="/1-catan.html">Catan</a> 20,00 €'
        self.assertEqual(motor.extract.analiza(h, "https://t.es/es/buscar?s=catan", "catan")[1], "https://t.es/es/buscar?s=catan&page=2")


if __name__ == "__main__":
    unittest.main()
