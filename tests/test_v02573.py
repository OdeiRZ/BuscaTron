"""v0.25.73: el icono de la bandeja vuelve solo cuando el Explorador de Windows se reinicia."""
import sys
import threading
import time
import unittest
from unittest import mock

from buscatron import bandeja


@unittest.skipUnless(sys.platform == "win32", "solo Windows")
class IconoQueVuelve(unittest.TestCase):
    def _con_barra(self, hay_barra):
        """La ventana (oculta) de verdad, con una barra de tareas de mentira: no se pone ningún icono."""
        barra = {"hay": hay_barra, "icono": False}

        def avisa(orden, _nid):
            if not barra["hay"] or orden == bandeja.NIM_ADD and barra["icono"] or orden != bandeja.NIM_ADD and not barra["icono"]:
                return 0
            barra["icono"] = orden != bandeja.NIM_DELETE
            return 1
        for p in (mock.patch.dict(bandeja._state, {"hwnd": None, "nid": None, "ok": False}), mock.patch.object(bandeja, "shell32", mock.Mock(Shell_NotifyIconW=avisa))):
            p.start()
            self.addCleanup(p.stop)
        listo = threading.Event()
        h = threading.Thread(target=bandeja._bucle, args=(listo,), daemon=True)
        h.start()
        self.assertTrue(listo.wait(5))
        self.addCleanup(h.join, 5)
        self.addCleanup(bandeja.user32.PostMessageW, bandeja._state["hwnd"], 0x0012, 0, 0)        # WM_QUIT
        return barra

    def _barra_nueva(self, barra):
        barra["hay"] = True
        bandeja.user32.PostMessageW(bandeja._state["hwnd"], bandeja.BARRA_NUEVA, 0, 0)
        for _ in range(100):
            if barra["icono"] and bandeja._state["ok"]:
                return True
            time.sleep(0.02)
        return False

    def test_el_explorador_se_reinicia(self):
        barra = self._con_barra(True)
        self.assertTrue(barra["icono"])
        barra["icono"] = False                           # el Explorador nuevo no conoce los iconos de antes
        self.assertTrue(self._barra_nueva(barra))
        self.assertTrue(self._barra_nueva(barra))        # el mismo aviso con el icono puesto (cambio de escala): sigue puesto

    def test_arranca_antes_que_la_barra(self):
        barra = self._con_barra(False)
        self.assertFalse(bandeja._state["ok"])
        self.assertTrue(self._barra_nueva(barra))


if __name__ == "__main__":
    unittest.main()
