"""Base de datos SQLite local."""
import os
import sqlite3

from . import tiendas as cfg

RUTA = os.path.join(cfg.RAIZ, "buscatron.db")

ESQUEMA = """
CREATE TABLE IF NOT EXISTS precios(
    ts REAL, consulta TEXT, tienda TEXT, titulo TEXT, url TEXT, precio REAL, agotado INTEGER, seg_id INTEGER, preventa INTEGER DEFAULT 0);
CREATE INDEX IF NOT EXISTS ix_precios_url ON precios(url, ts);
CREATE TABLE IF NOT EXISTS seguimientos(
    id INTEGER PRIMARY KEY AUTOINCREMENT, nombre TEXT, consulta TEXT, incluir TEXT DEFAULT '', excluir TEXT DEFAULT '',
    pmin REAL, pmax REAL, objetivo REAL, bajo_historico REAL DEFAULT 0, sin_agotados INTEGER DEFAULT 1,
    canales TEXT DEFAULT 'app', castellano INTEGER DEFAULT 1, opciones TEXT DEFAULT '{}', cada_horas REAL DEFAULT 12, activo INTEGER DEFAULT 1, ultima REAL DEFAULT 0, estado TEXT DEFAULT '');
CREATE TABLE IF NOT EXISTS busquedas(
    id INTEGER PRIMARY KEY AUTOINCREMENT, ts REAL, consulta TEXT, firma TEXT, params TEXT, resultados TEXT, total INTEGER, informe TEXT, webs TEXT);
CREATE INDEX IF NOT EXISTS ix_busquedas ON busquedas(ts);
CREATE TABLE IF NOT EXISTS idiomas(url TEXT PRIMARY KEY, valor TEXT, codigo TEXT, ts REAL);
CREATE TABLE IF NOT EXISTS fichas(url TEXT PRIMARY KEY, idioma TEXT, agotado INTEGER, preventa INTEGER, ts REAL);
CREATE TABLE IF NOT EXISTS ignorados(clave TEXT PRIMARY KEY, titulo TEXT, ts REAL);
CREATE TABLE IF NOT EXISTS estado_tiendas(host TEXT, ts REAL, consulta TEXT, encontrados INTEGER, error TEXT);
CREATE INDEX IF NOT EXISTS ix_estado_tiendas ON estado_tiendas(host, ts);
CREATE TABLE IF NOT EXISTS objetivos(clave TEXT PRIMARY KEY, titulo TEXT, precio REAL, ts REAL);
CREATE TABLE IF NOT EXISTS alias_grupos(de TEXT PRIMARY KEY, a TEXT, ts REAL);
CREATE TABLE IF NOT EXISTS vinculos_amazon(clave TEXT PRIMARY KEY, asin TEXT, titulo TEXT, ts REAL);
CREATE TABLE IF NOT EXISTS caidas(host TEXT PRIMARY KEY, desde REAL, fallos INTEGER);
CREATE TABLE IF NOT EXISTS camel_extremos(asin TEXT PRIMARY KEY, minimo REAL, fecha_minimo TEXT, maximo REAL, fecha_maximo TEXT, media REAL, actual REAL, ts REAL);
CREATE TABLE IF NOT EXISTS camel_lecturas(asin TEXT PRIMARY KEY, texto TEXT, problemas TEXT, ancho INTEGER, guardado INTEGER, ts REAL);
CREATE TABLE IF NOT EXISTS ref_extra(asin TEXT PRIMARY KEY, titulo TEXT, ts REAL);
CREATE TABLE IF NOT EXISTS limites_avisados(asin TEXT, tipo TEXT, valor REAL, ts REAL, PRIMARY KEY(asin, tipo));
CREATE TABLE IF NOT EXISTS recordatorios(host TEXT, ts_importado REAL, PRIMARY KEY(host, ts_importado));
CREATE TABLE IF NOT EXISTS importados(
    host TEXT, ts REAL, consulta TEXT, titulo TEXT, url TEXT, precio REAL, agotado INTEGER DEFAULT 0, preventa INTEGER DEFAULT 0);
CREATE INDEX IF NOT EXISTS ix_importados ON importados(host, ts);
CREATE TABLE IF NOT EXISTS avisos(
    id INTEGER PRIMARY KEY AUTOINCREMENT, ts REAL, seg_id INTEGER, titulo TEXT, tienda TEXT, url TEXT, precio REAL, motivo TEXT, oculto INTEGER DEFAULT 0);
"""


def limpia(dias=180, ahora=None):
    """Compacta el historial: de los precios de hace más de `dias` deja uno por producto, vigilada y día (el más bajo), y poda
    las tablas auxiliares. Devuelve cuántas filas se borraron de cada tabla."""
    import time
    ahora = ahora or time.time()
    corte = ahora - dias * 86400
    borradas = {}
    with conecta() as c:
        borradas["precios"] = c.execute("""DELETE FROM precios WHERE ts < ? AND rowid NOT IN (
            SELECT rid FROM (SELECT rowid rid, ROW_NUMBER() OVER (PARTITION BY url, seg_id, CAST(ts / 86400 AS INTEGER) ORDER BY agotado, precio, rowid) n
                             FROM precios WHERE ts < ?) WHERE n = 1)""", (corte, corte)).rowcount
        borradas["fichas"] = c.execute("DELETE FROM fichas WHERE ts < ?", (ahora - 60 * 86400,)).rowcount
        borradas["idiomas"] = c.execute("DELETE FROM idiomas WHERE ts < ?", (ahora - 60 * 86400,)).rowcount
        borradas["importados"] = c.execute("DELETE FROM importados WHERE ts < ?", (ahora - 7 * 86400,)).rowcount
        borradas["recordatorios"] = c.execute("DELETE FROM recordatorios WHERE ts_importado < ?", (ahora - 7 * 86400,)).rowcount
        # un aviso quitado solo sirve para no repetirlo durante 30 días (seguimiento.REAVISO_DIAS)
        borradas["avisos"] = c.execute("DELETE FROM avisos WHERE oculto IN (1, 2, 3) AND ts < ?", (ahora - 60 * 86400,)).rowcount
        borradas["estado_tiendas"] = c.execute("""DELETE FROM estado_tiendas WHERE rowid NOT IN (
            SELECT rid FROM (SELECT rowid rid, ROW_NUMBER() OVER (PARTITION BY host ORDER BY ts DESC) n FROM estado_tiendas) WHERE n <= 30) AND ts < ?""", (ahora - 40 * 86400,)).rowcount
    return borradas


_preparadas = set()        # bases a las que ya se aplicó el esquema en esta ejecución


class _Conexion(sqlite3.Connection):
    """Como la de sqlite3, pero `with` además de confirmar los cambios cierra la conexión al terminar el bloque."""
    def __exit__(self, *exc):
        try:
            return super().__exit__(*exc)
        finally:
            self.close()


def conecta(ruta=None):
    ruta = ruta or RUTA
    c = sqlite3.connect(ruta, timeout=30, factory=_Conexion)
    c.row_factory = sqlite3.Row
    if ruta not in _preparadas:
        _prepara(c)
        _preparadas.add(ruta)
    return c


def _prepara(c):
    """Crea las tablas que falten y añade las columnas nuevas a las bases de versiones anteriores."""
    c.executescript(ESQUEMA)
    try:
        c.execute("ALTER TABLE precios ADD COLUMN seg_id INTEGER")  # bases creadas por el prototipo
    except sqlite3.OperationalError:
        pass
    for tabla, columna in (("seguimientos", "castellano INTEGER DEFAULT 1"), ("seguimientos", "opciones TEXT DEFAULT '{}'"),
                           ("precios", "preventa INTEGER DEFAULT 0"), ("avisos", "oculto INTEGER DEFAULT 0"),
                           ("precios", "clave TEXT"), ("seguimientos", "duracion REAL"), ("avisos", "pendiente INTEGER DEFAULT 0"),
                           ("avisos", "avisado REAL"), ("caidas", "rechazos INTEGER DEFAULT 0"), ("fichas", "leida REAL"), ("avisos", "repaso INTEGER")):     # repaso NULL: aviso de antes, no se sabe   # bases creadas por versiones anteriores
        try:
            c.execute(f"ALTER TABLE {tabla} ADD COLUMN {columna}")
        except sqlite3.OperationalError:
            pass
    c.execute("CREATE INDEX IF NOT EXISTS ix_precios_clave ON precios(clave, ts)")
    c.execute("CREATE INDEX IF NOT EXISTS ix_estado_consulta ON estado_tiendas(consulta, ts)")
    c.execute("CREATE INDEX IF NOT EXISTS ix_precios_titulo ON precios(titulo)")
    # a qué precio se avisó, para los avisos de antes: lo que costaba al avisar (si luego subió, su precio ya es otro)
    c.execute("UPDATE avisos SET avisado=COALESCE((SELECT MIN(p.precio) FROM precios p WHERE p.url=avisos.url AND p.agotado=0 "
              "AND (p.seg_id=avisos.seg_id OR p.seg_id IS NULL) AND p.ts BETWEEN avisos.ts-300 AND avisos.ts+3600), precio) "
              "WHERE avisado IS NULL")
    c.commit()
