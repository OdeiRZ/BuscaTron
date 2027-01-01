"""Lista de seguimiento: búsquedas vigiladas y reglas de aviso."""
import concurrent.futures
import json
import re
import statistics
import threading
import time

from . import ajustes, bd, motor, notifica, progreso

CAMPOS = ("nombre", "consulta", "incluir", "excluir", "pmin", "pmax", "objetivo", "bajo_historico",
          "sin_agotados", "castellano", "opciones", "canales", "cada_horas", "activo")
OPCIONES = {"preventas": False, "con_envio": False, "segunda_mano": False, "abierta": False, "region": "es", "paginas": None, "idioma": None, "resumen": False, "alguna": "", "tipos": [], "sin_tiendas": []}
NO_SON_DE_BUSQUEDA = ("resumen", "tipos", "sin_tiendas")
# Lo que cambia el resultado de una revisión: si lo editas mientras se revisa, se repite con lo nuevo al acabar
# (el nombre, la frecuencia, los canales o pausarla no hacen falta).
DE_LA_BUSQUEDA = ("consulta", "incluir", "excluir", "pmin", "pmax", "objetivo", "bajo_historico", "sin_agotados", "castellano", "opciones")      # opciones del seguimiento que el motor no recibe
MIN_OBSERVACIONES = 4      # mínimo de precios previos de un artículo para fiarse de su media
REAVISO_DIAS = 30
RARO = 0.4                 # un 40 % por debajo de la mediana de las demás tiendas: «precio raro»
SOSPECHOSO = 0.15          # una web fuera de tu lista más de un 15 % por debajo de tu tienda más barata: no se avisa
NO_VERIFICADA = " · ⚠️ web fuera de tu lista, no verificada: compruébala antes de comprar"
FICHAS_POR_AVISO = 4       # fichas que se leen por tienda antes de avisar (las más baratas; el resto, con lo ya sabido)
_cerrojo = threading.Lock()
_en_curso = {}         # id → cuándo empezó su revisión
_turno = threading.Lock()          # las revisiones, de una en una
_pegados_pendientes = {}           # id → tiendas pegadas mientras se revisaba
_fin_revision = [0.0]              # cuándo acabó la última revisión (automática, «Buscar ahora» o /revisar)


def fin_revision():
    return _fin_revision[0]


def en_curso():
    """¿Hay alguna revisión en marcha (o esperando su turno)?"""
    with _cerrojo:
        return bool(_en_curso)


def _num(v):
    try:
        return float(str(v).replace(",", ".")) if str(v).strip() != "" else None
    except ValueError:
        return None


def objetivo_de(seg):
    """A qué precio avisa una vigilada: su «Avisarme si cuesta como mucho» o, si está vacío, su precio máximo (con un
    máximo y sin aviso no avisaría nunca)."""
    return seg["objetivo"] if seg.get("objetivo") is not None else seg.get("pmax")


def opciones_de(seg):
    """Opciones de búsqueda de un seguimiento (JSON en la base de datos), completadas con los valores por defecto."""
    o = seg.get("opciones") or "{}"
    try:
        d = o if isinstance(o, dict) else json.loads(o)        # ya leídas (lista()) o tal cual en la base de datos
    except ValueError:
        d = {}
    return {k: d.get(k, v) for k, v in OPCIONES.items()}


def lista():
    with bd.conecta() as c:
        filas = [dict(r) for r in c.execute("SELECT * FROM seguimientos ORDER BY id")]
    with _cerrojo:
        en_curso = dict(_en_curso)
    objs = motor.objetivos()
    for f in filas:
        f["opciones"] = opciones_de(f)      # para la web: un objeto, no un texto
        frases = motor.frases_de_grupo(f["consulta"], f["opciones"].get("alguna", ""), vigilada=True) if objs else []
        k = motor.clave_objetivo({"titulo": f["consulta"], "grupo": "f:" + frases[0] if len(frases) == 1 else None}, objs) if objs else None
        f["objetivo_juego"] = objs[k]["precio"] if k else None     # tu 🎯 del juego que vigila: manda sobre el de la vigilada
        f["revisando"] = f["id"] in en_curso
        f["revisando_desde"] = en_curso.get(f["id"])     # para que la web diga cuánto lleva
    return filas


def _opciones(o):
    o = o if isinstance(o, dict) else {}
    region = o.get("region") if o.get("region") in ("es", "ue", "mundo") else "es"
    paginas = _num(o.get("paginas", ""))
    return {"preventas": bool(o.get("preventas")), "con_envio": bool(o.get("con_envio")), "segunda_mano": bool(o.get("segunda_mano")),
            "abierta": bool(o.get("abierta")), "region": region, "paginas": int(min(max(paginas, 1), 6)) if paginas else None,
            "idioma": o.get("idioma") if o.get("idioma") in ("castellano", "estricto", "todos") else None,
            "resumen": bool(o.get("resumen")), "alguna": str(o.get("alguna") or "").strip()[:500],
            "tipos": [t for t in motor.TIPOS if t in (o.get("tipos") or [])],
            "sin_tiendas": [h for h in (o.get("sin_tiendas") or []) if isinstance(h, str)][:300]}


def guarda(d):
    """Crea o actualiza (si trae id). Devuelve el id."""
    v = {"nombre": (d.get("nombre") or d.get("consulta") or "").strip(),
         "consulta": (d.get("consulta") or "").strip(),
         "incluir": d.get("incluir", ""), "excluir": d.get("excluir", ""),
         "pmin": _num(d.get("pmin", "")), "pmax": _num(d.get("pmax", "")),
         "objetivo": _num(d.get("objetivo", "")), "bajo_historico": _num(d.get("bajo_historico", "")) or 0,
         "sin_agotados": 1 if d.get("sin_agotados", True) else 0,
         "castellano": 1 if d.get("castellano", True) else 0,
         "opciones": json.dumps(_opciones(d.get("opciones"))),
         "canales": d.get("canales", "app") or "app",
         "cada_horas": max(0.25, _num(d.get("cada_horas", 12)) or 12),
         "activo": 1 if d.get("activo", True) else 0}
    if not motor.extract.normaliza(v["consulta"]).strip():
        raise ValueError("falta la búsqueda")
    if v["pmin"] is not None and v["pmax"] is not None and v["pmin"] > v["pmax"]:
        raise ValueError("el precio mínimo es mayor que el máximo: no encontraría nada")
    with bd.conecta() as c:
        if not d.get("id"):
            cur = c.execute("INSERT INTO seguimientos(" + ",".join(CAMPOS) + ") VALUES(" + ",".join("?" * len(CAMPOS)) + ")",
                            [v[k] for k in CAMPOS])
            return cur.lastrowid
        if "activo" not in d:      # editar sin decir nada de la pausa la deja como estaba
            fila = c.execute("SELECT activo FROM seguimientos WHERE id=?", (d["id"],)).fetchone()
            v["activo"] = fila["activo"] if fila else 1
        n = c.execute("UPDATE seguimientos SET " + ",".join(f"{k}=?" for k in CAMPOS) + " WHERE id=?",
                      [v[k] for k in CAMPOS] + [d["id"]]).rowcount
    if not n:
        raise ValueError("esa búsqueda vigilada ya no existe (la borraste desde otro sitio): recarga la página")
    limpia_avisos_por_filtros(int(d["id"]))      # los avisos que los filtros nuevos descartan, fuera
    return int(d["id"])


def pausa(seg_id, activo):
    """Pausa o reanuda sin tocar nada más (una página abierta de antes no pisa lo que editaste en otro sitio)."""
    with bd.conecta() as c:
        if not c.execute("UPDATE seguimientos SET activo=? WHERE id=?", (int(bool(activo)), seg_id)).rowcount:
            raise ValueError("esa búsqueda vigilada ya no existe (la borraste desde otro sitio): recarga la página")


def borra(seg_id):
    """Borra el seguimiento y sus avisos (el historial de precios se conserva)."""
    with bd.conecta() as c:
        c.execute("DELETE FROM avisos WHERE seg_id=?", (seg_id,))
        c.execute("DELETE FROM seguimientos WHERE id=?", (seg_id,))


def avisos(limite=500):
    """Avisos visibles, del más reciente al más antiguo. «grupo»: el producto al que pertenece (vigilada + producto), para
    juntar en la página las variantes de nombre del mismo juego (Civil War en cinco tiendas, cinco títulos distintos)."""
    with bd.conecta() as c:
        filas = [dict(r) for r in c.execute("SELECT * FROM avisos WHERE oculto=0 ORDER BY ts DESC LIMIT ?", (limite,))]
        segs = {r["id"]: dict(r) for r in c.execute("SELECT id, nombre, consulta, opciones FROM seguimientos")}
    tiendas_ = {t["host"]: t for t in motor.cfg.carga()}
    objs = motor.objetivos()
    por_seg = {}
    for a in filas:
        por_seg.setdefault(a["seg_id"], []).append(a)
    for sid, avs in por_seg.items():       # juntos: así se funden las variantes de nombre del mismo juego
        s = segs.get(sid) or {}
        for a, g in zip(avs, motor.grupos([a["titulo"] for a in avs], s.get("consulta") or "", opciones_de(s).get("alguna", "") if s else "", vigilada=True)):
            a["_g"], a["_o"] = g["grupo"], g["oculto"]
    filas = [a for a in filas if not a.pop("_o")]       # un producto que ocultaste, con cualquier nombre
    for a in filas:
        g = a.pop("_g")
        a["grupo"] = f"{a['seg_id']}|{g}"
        a["nombre_grupo"] = nombre_de_grupo(segs.get(a["seg_id"]), g)
        k = motor.clave_objetivo({"grupo": g, "titulo": a["titulo"]}, objs)
        a["objetivo_producto"], a["objetivo_clave"] = (objs[k]["precio"], k) if k else (None, g)
        a["envio"] = motor.envio_de(tiendas_.get(a["tienda"], {}), a["precio"])      # None: no se sabe
    return filas


def marca_vistos(hasta):
    """El último aviso que ya has visto (igual en todos tus dispositivos); sube a `hasta` si es mayor. Nunca pasa del último
    aviso que existe: con una base restaurada de una copia, los avisos nuevos vuelven a salir como nuevos."""
    with bd.conecta() as c:
        maximo = c.execute("SELECT COALESCE(MAX(id), 0) FROM avisos").fetchone()[0]
    with ajustes._cerrojo:
        visto = int(ajustes.carga().get("avisos_vistos") or 0)
        nuevo = min(max(visto, hasta), maximo)
        if nuevo != visto:
            ajustes.guarda({"avisos_vistos": nuevo})
    return nuevo


def borra_aviso(aviso_id):
    """Quita un aviso de la lista. Se oculta en vez de borrarse: BuscaTron recuerda que ya avisó de ese producto,
    así que no vuelve a avisar por Telegram salvo que baje más de precio (o pasen 30 días)."""
    with bd.conecta() as c:
        c.execute("UPDATE avisos SET oculto=1 WHERE id=?", (aviso_id,))


def borra_avisos(ids):
    """Quita varios avisos de una vez (los de un producto en todas sus tiendas)."""
    with bd.conecta() as c:
        c.executemany("UPDATE avisos SET oculto=1 WHERE id=?", [(int(i),) for i in ids])


def _edad(ts):
    h = (time.time() - ts) / 3600
    return "hace menos de 1 h" if h < 1 else f"hace {round(h)} h" if h < 48 else f"hace {round(h / 24)} días"


def vacia_avisos():
    """Vacía la lista. Se ocultan en vez de borrarse, como al quitar uno: si no, la siguiente revisión volvía a mandar
    por Telegram todo lo que sigue cumpliendo."""
    with bd.conecta() as c:
        c.execute("UPDATE avisos SET oculto=1")


def limpia_avisos(seg_id, res, informe, desde=None):
    """Retira los avisos de ofertas que ya no salen. Solo se tocan los de tiendas que han respondido en esta revisión: un
    fallo de red no borra nada. Si la tienda enseñó su listado entero y ya no está, se quita (si vuelve, es noticia y se
    avisa). Si su listado tenía más páginas que no se leyeron (el límite de páginas, una tienda en «suave»), puede estar en
    una de ellas: solo deja de verse (oculto=2), recordando a qué precio te llegó, y si vuelve igual o más caro reaparece
    sin mandártelo otra vez. Pero si salió y no pasa (p. ej. agotado; lo dicen los precios apuntados desde `desde`, el
    comienzo de esta revisión), sí se quita: al volver, es noticia. Los que siguen se ponen al día en _registra_avisos,
    después de leer las fichas y con las mismas reglas con las que se crean."""
    vivas = {x["url"] for x in res}
    nombres = {(x.get("tienda"), x.get("titulo")) for x in res}     # el mismo producto con otro enlace (su ficha o el listado)
    cortadas = {h for h, i in informe.items() if i.get("cortado")}
    repasos_cortados = {h for h, i in informe.items() if i.get("repaso_cortado")}
    sin_respuesta = {h for h, i in informe.items() if i.get("caida") or i.get("parcial")       # a medias: tampoco se sabe
                     or i.get("error") in motor.NO_CONSULTADAS}
    abierta_fallida = bool(informe.get("Búsqueda abierta", {}).get("caida"))
    lista = motor.cfg.carga()
    mias = {t["host"] for t in lista}
    manuales = {t["host"] for t in lista if t.get("manual") or motor.cfg.nunca(t["host"])}
    with bd.conecta() as c:
        vistos = [] if desde is None else c.execute("SELECT url FROM precios WHERE seg_id=? AND ts>=?",
                                                    (seg_id, desde)).fetchall()
        v_urls = {v["url"] for v in vistos}
        for r in c.execute("SELECT id, url, tienda, titulo, oculto, ts, repaso FROM avisos WHERE seg_id=?", (seg_id,)).fetchall():
            if r["tienda"] in informe:
                intocable = r["tienda"] in sin_respuesta
            elif r["tienda"] in mias:  # tienda tuya que no se consultó (bloqueada o desactivada): no se sabe nada nuevo
                intocable = True
            else:                      # procede de la búsqueda abierta
                intocable = abierta_fallida
            if r["tienda"] in manuales:
                intocable = True       # «solo enlace»: si ya no está, es que caducó lo pegado, no que haya cambiado
            if r["url"] in vivas or (r["tienda"], r["titulo"]) in nombres or intocable:
                continue
            if r["oculto"] == 1:       # lo quitaste tú: «no se repetirá salvo que baje más de precio», también si vuelve
                # (los que oculta BuscaTron, oculto=3, siguen la regla de los demás)
                if time.time() - (r["ts"] or 0) >= REAVISO_DIAS * 86400:
                    c.execute("DELETE FROM avisos WHERE id=?", (r["id"],))
                continue
            # del repaso, o de antes de la v0.25.62 (NULL: no se sabe de dónde vino; se protege)
            cortada = r["tienda"] in cortadas or (r["repaso"] in (None, 1) and r["tienda"] in repasos_cortados)
            salio = r["url"] in v_urls                         # salió, pero no pasa (agotado…)
            if salio or not cortada or time.time() - (r["ts"] or 0) >= REAVISO_DIAS * 86400:
                c.execute("DELETE FROM avisos WHERE id=?", (r["id"],))     # ya no está (o ya no decide nada: pasó un mes)
            elif r["oculto"] == 0:
                c.execute("UPDATE avisos SET oculto=2 WHERE id=?", (r["id"],))

def _motivo(c, seg, x):
    """Devuelve el motivo del aviso o None. Si el producto tiene su propio objetivo (🎯), manda sobre el de la búsqueda."""
    propio = x.get("objetivo_producto")
    # «con envío incluido»: se compara lo que pagas (precio + envío) si se sabe el envío de la tienda
    con_envio = opciones_de(seg).get("con_envio") and x.get("envio") is not None
    p = round(x["precio"] + x["envio"], 2) if con_envio else x["precio"]
    cuesta = (f"cuesta {p:.2f} € con envío" if con_envio else f"cuesta {p:.2f} €").replace(".", ",")
    if propio is not None:
        if p <= propio:
            return cuesta + f", por debajo de tu objetivo para este producto de {propio:.2f} €".replace(".", ",")
    elif objetivo_de(seg) is not None and p <= objetivo_de(seg):
        return cuesta + f", por debajo de tu objetivo de {objetivo_de(seg):.2f} €".replace(".", ",")
    # Con un límite (tu 🎯 o el objetivo de la vigilada), solo avisa el precio: por debajo ya ha avisado arriba y por encima
    # no avisa nada. La bajada respecto a su precio habitual y la vuelta de stock son para las vigiladas sin límite.
    tope = _tope(seg, x)
    if seg["bajo_historico"] and tope is None:
        previos = [r[0] for r in c.execute(
            "SELECT precio FROM precios WHERE url=? AND ts < ? AND agotado=0 AND preventa=0",
            (x["url"], min(x["_ts"], x.get("importado") or x["_ts"])))]       # lo pegado: solo lo visto antes de pegarlo
        if len(previos) >= MIN_OBSERVACIONES:
            med = statistics.median(previos)
            if x["precio"] <= med * (1 - seg["bajo_historico"] / 100):
                return f"un {(1 - x['precio'] / med) * 100:.0f} % más barato que su precio habitual ({med:.2f} €)".replace(".", ",")
    # vuelve a haber stock: la última vez que se vio estaba agotado (solo sin límite, como el %)
    if not x.get("agotado") and not x.get("importado"):
        ult = c.execute("SELECT agotado FROM precios WHERE url=? AND ts < ? AND seg_id=? ORDER BY ts DESC LIMIT 1",
                        (x["url"], x["_ts"], seg.get("id"))).fetchone()
        if ult and ult[0] and tope is None:
            return f"vuelve a estar disponible a {x['precio']:.2f} €".replace(".", ",")
    return None


def _canales(seg):
    """Por dónde se envían los avisos de esta vigilada (además de la pestaña Avisos): Telegram y correo."""
    return [k for k in (seg.get("canales") or "").split(",") if k in notifica.CANALES]


def _se_envia(canales, x):
    """¿Este aviso sale de la app? No si la vigilada no tiene canales (Telegram, correo: _canales), ni si es de una web
    fuera de tu lista."""
    return bool(canales) and x.get("origen") != "web"


def _tope(seg, x):
    """Tu límite para este producto: su 🎯 o, si no tiene, el objetivo de la vigilada (o su precio máximo). None: sin límite."""
    return x["objetivo_producto"] if x.get("objetivo_producto") is not None else objetivo_de(seg)


def _apunta_aviso(c, seg_id, x, ts):
    """¿Se avisa de este producto? No si ya hay un aviso suyo de los últimos REAVISO_DIAS a este precio o a uno más bajo
    (también uno retirado porque dejó de salir, oculto=2). Si su aviso se quitó porque dejó de cumplir (p. ej. la tienda lo
    enseña agotado), al volver sí se avisa: es noticia. Lo usan las
    revisiones y lo pegado a mano, para que las dos decidan igual."""
    # El mismo producto de la misma tienda puede llegar por dos direcciones (su ficha, cuando la búsqueda salta a ella, o
    # el enlace del listado): también cuenta como ya avisado si coinciden tienda y nombre.
    ult = c.execute("SELECT precio, avisado, ts FROM avisos WHERE seg_id=? AND (url=? OR (tienda=? AND titulo=?)) AND NOT (pendiente=1 AND oculto IN (0, 2)) ORDER BY ts DESC LIMIT 1",
                    (seg_id, x["url"], x.get("tienda"), x.get("titulo"))).fetchone()      # los no enviados no cuentan: se reintentan
    # se compara con el precio al que SE AVISÓ (el aviso dice el de ahora, pero lo avisado es lo que cuenta)
    ref = (ult["avisado"] if ult["avisado"] is not None else ult["precio"]) if ult else None
    if ult and x["precio"] >= ref - 0.005 and ts - ult["ts"] < REAVISO_DIAS * 86400:
        return False
    c.execute("DELETE FROM avisos WHERE seg_id=? AND url=? AND pendiente=1 AND oculto IN (0, 2)", (seg_id, x["url"]))   # lo sustituye el nuevo
    # los anteriores del mismo producto en esa tienda dejan de verse: si no, al quitar el nuevo reaparecía el viejo (más caro)
    c.execute("UPDATE avisos SET oculto=3 WHERE seg_id=? AND oculto IN (0, 2) AND ts<? AND (url=? OR (tienda=? AND titulo=?))",
              (seg_id, ts, x["url"], x.get("tienda"), x.get("titulo")))     # solo de revisiones anteriores
    return True


def _vale(seg, opc, modo, x):
    """¿Cuenta esta oferta para la vigilada? No si está agotada (y no quieres agotados), es una preventa (y no las
    quieres) o no está en el idioma que pides. Una sola regla para avisos, pegados, límites de Amazon y resúmenes."""
    if (x.get("agotado") and seg["sin_agotados"]) or (x.get("preventa") and not opc.get("preventas")):
        return False
    # Web de la búsqueda abierta cuya ficha no dice si hay stock: sin confirmar no se avisa (si no quieres agotados)
    if x.get("origen") == "web" and x.get("stock_desconocido") and seg["sin_agotados"]:
        return False
    return modo == "todos" or motor.permite(x.get("idioma", "?"), x.get("idioma_seguro", False), modo)


def _contexto(c, seg, opc, res, ts):
    """(medianas, min_mio) de cada producto: su precio habitual entre tus tiendas (con 3 o más), para el «precio raro», y lo
    más barato en tus tiendas activas de juego nuevo, para la web sospechosa. Sin agotados, preventas ni segunda mano."""
    por_grupo = {}
    for x in res:
        if not x.get("agotado") and not x.get("preventa") and x.get("origen") != "segunda_mano":
            por_grupo.setdefault(x.get("grupo"), {}).setdefault(x["tienda"], x["precio"])
    vistos = [dict(r) for r in c.execute("SELECT tienda, titulo, url, precio FROM precios WHERE seg_id=? AND ts>=? AND agotado=0 AND preventa=0",
                                         (seg["id"], (seg.get("ultima") or ts) - 60))]      # lo pegado trae una sola tienda
    stock = motor.stock_de_fichas([v["url"] for v in vistos])
    vistos = [v for v in vistos if not stock.get(v["url"], (None, None))[0]]
    for v, g in zip(vistos, motor.grupos([v["titulo"] for v in vistos], seg["consulta"], opc.get("alguna", ""), vigilada=True)):
        por_grupo.setdefault(g["grupo"], {}).setdefault(v["tienda"], v["precio"])
    medianas = {g: statistics.median(p.values()) for g, p in por_grupo.items() if g and len(p) >= 3}
    # lo más barato de cada producto en TUS tiendas: una web desconocida muy por debajo suele ser una tienda falsa
    # (solo tus tiendas activas de juego nuevo: ni una web de fuera vista en una revisión anterior ni un usado de segunda mano)
    mias = _tus_tiendas(referencia=True)
    min_mio = {g: min(v for t, v in p.items() if _host(t) in mias) for g, p in por_grupo.items() if any(_host(t) in mias for t in p)}
    return medianas, min_mio


def _completa(seg, opc, modo, x, motivo, medianas, min_mio):
    """El motivo con sus advertencias, con lo que se sabe AHORA de la oferta; None si no avisa (no cumple, no vale para la
    vigilada o es una web sospechosa). Una sola regla para el aviso nuevo y para poner al día el que ya había."""
    if not motivo or not _vale(seg, opc, modo, x):
        return None
    med = medianas.get(x.get("grupo"))
    if med and x.get("origen") != "segunda_mano" and x["precio"] < med * (1 - RARO):
        motivo += (f" · ⚠️ {(1 - x['precio'] / med) * 100:.0f} % más barato que en tus demás tiendas ({med:.2f} €):"
                   " puede ser un chollo o un error, compruébalo").replace(".", ",", 1)
    if x.get("origen") == "web":
        mio = min_mio.get(x.get("grupo"))
        if mio and x["precio"] < mio * (1 - SOSPECHOSO):
            return None                 # sospechoso: se ve en la app, con su advertencia, pero no se avisa
        motivo += NO_VERIFICADA
    if modo != "todos" and not (x.get("idioma") == "es" and x.get("idioma_seguro")):
        motivo += " · idioma sin confirmar"
    if x.get("importado"):              # no se consulta en directo: es lo que pegaste a mano
        motivo += f" · precio pegado a mano {_edad(x['importado'])}, sin comprobar en directo"
    return motivo


def _registra_avisos(c, seg, opc, modo, res, ts):
    """Los avisos nuevos de estos resultados para la vigilada: los apunta y los devuelve (con su motivo). Antes pone al día
    los que ya había de estas ofertas (también los que no se pudieron enviar): su precio y su motivo de ahora, o los quita
    si ya no avisarían. Para saberlo se mira la oferta de ahora (precio, stock, idioma) frente a lo visto ANTES de ese
    aviso: si no, una oferta repetida revisión tras revisión acaba siendo «su precio habitual» y su aviso se iría con la
    oferta aún en pie; y un «vuelve a estar disponible» sigue mientras haya stock. Pasados REAVISO_DIAS ya no es noticia:
    solo sigue si hoy saldría como aviso nuevo (con la misma regla). Al ponerlo al día, «avisado» no cambia: es el precio
    con el que te llegó (se fija al crearlo y, si se reenvía, al llegarte, en _envia_avisos) y decide si se vuelve a
    avisar (_apunta_aviso). La usan las revisiones y lo pegado a mano, para que las dos
    decidan exactamente igual."""
    nuevos = []
    canales = _canales(seg)
    medianas, min_mio = _contexto(c, seg, opc, res, ts)
    previos, por_nombre, vivas = {}, {}, {x["url"] for x in res}
    for r in c.execute("SELECT id, url, tienda, titulo, precio, motivo, ts, pendiente, oculto, repaso FROM avisos WHERE seg_id=? "
                       "AND oculto IN (0, 2) AND ts<? ORDER BY ts", (seg["id"], ts)):     # también los retirados (vuelven)
        previos[r["url"]] = r            # el más reciente de cada oferta
        if r["url"] not in vivas:        # el mismo producto puede volver con otro enlace (su ficha o el del listado)
            por_nombre[(r["tienda"], r["titulo"])] = r
    for x in res:
        x["_ts"] = ts
        real = _motivo(c, seg, x)
        motivo = _completa(seg, opc, modo, x, real, medianas, min_mio)
        previo = previos.get(x["url"]) or por_nombre.pop((x.get("tienda"), x.get("titulo")), None)
        if previo:
            # frente a lo visto antes del aviso; pasado un mes, como un aviso de hoy (una bajada que dura es ya su precio)
            antes = previo["ts"] if ts - previo["ts"] < REAVISO_DIAS * 86400 else ts
            sigue = motivo if antes == ts else _completa(seg, opc, modo, x, _motivo(c, seg, {**x, "_ts": antes}), medianas, min_mio)
            if not sigue:
                c.execute("DELETE FROM avisos WHERE id=?", (previo["id"],))      # ya no avisaría
            elif (sigue != previo["motivo"] or abs(x["precio"] - previo["precio"]) > 0.005 or previo["oculto"]
                  or previo["url"] != x["url"] or previo["repaso"] != int(bool(x.get("repaso")))):
                # un retirado que vuelve reaparece (sin mandarse: ya te llegó); y se apunta si vino del repaso
                c.execute("UPDATE avisos SET precio=?, motivo=?, avisado=COALESCE(avisado, ?), url=?, oculto=0, repaso=? WHERE id=?",
                          (x["precio"], sigue, previo["precio"], x["url"], int(bool(x.get("repaso"))), previo["id"]))
            if previo["pendiente"] and sigue:     # no se pudo enviar: se reintenta ESE aviso (no es uno nuevo)
                if _se_envia(canales, x):
                    nuevos.append({**x, "motivo": sigue, "_aviso_id": previo["id"], "_reenvio": True})
                else:                   # ya no hay por dónde enviarlo: deja de estar pendiente
                    c.execute("UPDATE avisos SET pendiente=0 WHERE id=?", (previo["id"],))
                continue
        if real and motivo and _apunta_aviso(c, seg["id"], x, ts):
            cur = c.execute("INSERT INTO avisos(ts,seg_id,titulo,tienda,url,precio,motivo,avisado,repaso) VALUES(?,?,?,?,?,?,?,?,?)",
                            (ts, seg["id"], x["titulo"], x["tienda"], x["url"], x["precio"], motivo, x["precio"], int(bool(x.get("repaso")))))
            nuevos.append({**x, "motivo": motivo, "_aviso_id": cur.lastrowid})
    return nuevos


def solo_nuevos(avisos):
    """Los avisos nuevos de verdad (sin los reintentos de los que no se pudieron enviar), para contarlos o enseñarlos."""
    return [x for x in avisos if not x.get("_reenvio")]


def _envia_avisos(seg, nuevos, ts):
    """Manda los avisos nuevos por los canales de la vigilada. Si no llegan por ninguno, quedan pendientes y la
    siguiente revisión lo intenta otra vez (antes se daban por avisados y no se repetían en 30 días)."""
    canales = _canales(seg)
    nuevos = [x for x in nuevos if _se_envia(canales, x)]      # webs fuera de tu lista: solo en la app, con su advertencia
    if not nuevos or not canales:
        return {}
    grupos = agrupa(nuevos)
    nombres = _nombres()
    lineas = [linea_grupo(g, con_motivo=True, nombres=nombres, otras=OTRAS_EN_AVISO) for g in grupos[:10]]
    if len(grupos) > 10:
        lineas.append(f"… y {len(grupos) - 10} productos más en la pestaña Avisos")
    envio = notifica.envia(canales, f"BuscaTron · {seg['nombre']}", "\n\n".join(lineas))
    llego = any(v is None for v in envio.values())                  # por algún canal llegó
    reintentar = not llego and any(v and not notifica.permanente(v) for v in envio.values())   # lo pasajero, sí
    # lo que sale en el mensaje: de cada uno de los 10 primeros productos, su oferta y las OTRAS_EN_AVISO que se nombran
    en_el_mensaje = {id(x) for g in grupos[:10] for x in g[:1 + OTRAS_EN_AVISO]}
    with bd.conecta() as c:
        for x in nuevos:
            if x.get("_aviso_id"):
                if reintentar:         # no llegó: se reintenta en la siguiente revisión
                    c.execute("UPDATE avisos SET pendiente=1 WHERE id=?", (x["_aviso_id"],))
                elif llego and id(x) in en_el_mensaje:   # te llegó: lo avisado es ese precio (un reintento puede ser otro)
                    c.execute("UPDATE avisos SET pendiente=0, avisado=? WHERE id=?", (x["precio"], x["_aviso_id"]))
                else:                  # sin canal que funcione (falta el token…) o resumido: no se reintenta
                    c.execute("UPDATE avisos SET pendiente=0 WHERE id=?", (x["_aviso_id"],))
            elif reintentar:           # sin su número de aviso (quien llama lo apuntó él): por su enlace y su revisión
                c.execute("UPDATE avisos SET pendiente=1 WHERE seg_id=? AND url=? AND ts=?", (seg["id"], x["url"], ts))
    return envio


def revisa(seg_id, enviar=True, automatica=False):
    """Ejecuta un seguimiento ahora. Devuelve {'resultados': n, 'avisos': [...], 'envio': {...}}."""
    from . import servicio
    with _cerrojo:
        if seg_id in _en_curso or servicio.saliendo():      # ya en marcha, o BuscaTron reiniciándose: no se empieza
            return {"ocupado": True}
        _en_curso[seg_id] = time.time()
    try:
        with bd.conecta() as c:
            fila = c.execute("SELECT nombre, duracion FROM seguimientos WHERE id=?", (seg_id,)).fetchone()
        with progreso.tarea(f"vigilada:{seg_id}", "vigilada", fila["nombre"] if fila else "Vigilada", fila["duracion"] if fila else None):
            progreso.fase(progreso.actual(), "Esperando a que acabe otra revisión")
            with _turno:                  # una revisión consulta todas las tiendas: dos a la vez serían una ráfaga
                if servicio.saliendo():
                    return {"ocupado": True}
                with servicio.trabajo("revision"):     # cuenta como trabajo solo al empezar: un reinicio no espera a toda la cola
                    progreso.reinicia(progreso.actual())
                    return _vueltas(seg_id, enviar, automatica)
    finally:
        _fin_revision[0] = time.time()
        with _cerrojo:
            _en_curso.pop(seg_id, None)
            pendientes = _pegados_pendientes.pop(seg_id, set())
        for h in pendientes:              # pegaste mientras se revisaba: ahora sí pasa por sus avisos (solo esta vigilada)
            try:
                _pegado_diferido(seg_id, h, enviar)
            except Exception:             # noqa: BLE001  (no debe tapar el resultado o el error de la revisión)
                pass


def _vueltas(seg_id, enviar, automatica=False):
    """Revisa y, si la editaste mientras tanto, otra vez con lo nuevo (como mucho una vez más: cada vuelta consulta todas las tiendas)."""
    for vuelta in range(2):
        r, usada = _revisa(seg_id, enviar, automatica)
        with bd.conecta() as c:
            ahora = c.execute("SELECT * FROM seguimientos WHERE id=?", (seg_id,)).fetchone()
            if ahora is None:              # la borraste mientras se revisaba: que no queden sus avisos
                c.execute("DELETE FROM avisos WHERE seg_id=?", (seg_id,))
                return r
        if all(ahora[k] == usada[k] for k in DE_LA_BUSQUEDA):
            return r
    return r


def _revisa(seg_id, enviar, automatica=False):
    """Una revisión con la vigilada tal como está ahora. Devuelve (resultado, vigilada usada)."""
    try:
        with bd.conecta() as c:
            seg = c.execute("SELECT * FROM seguimientos WHERE id=?", (seg_id,)).fetchone()
        if not seg:
            raise ValueError("seguimiento inexistente")
        seg = dict(seg)
        ts = time.time()
        sin = set(opciones_de(seg).get("sin_tiendas") or [])
        hosts = [t["host"] for t in motor.cfg.carga() if (t.get("activa", True) or t.get("bloqueo")) and t["host"] not in sin] if sin else None
        res, informe = motor.buscar(seg["consulta"], seg["incluir"], seg["excluir"], bool(seg["sin_agotados"]),
                                    hosts, seg["pmin"], seg["pmax"], seg_id,
                                    castellano=bool(seg["castellano"]), automatica=automatica,
                                    **{k: v for k, v in opciones_de(seg).items() if k not in NO_SON_DE_BUSQUEDA})
        opc = opciones_de(seg)
        res = [x for x in res if tipo_vale(opc, x["titulo"])]
        limpia_avisos(seg_id, res, informe, ts)
        modo = motor.modo_idioma(bool(seg["castellano"]), opc.get("idioma"))
        # Antes de avisar se mira la ficha de cada candidato: el listado no siempre dice si está agotado, si es una
        # preventa o en qué idioma está (Amazon traduce sus títulos).
        with bd.conecta() as c0:
            avs = c0.execute("SELECT url, pendiente FROM avisos WHERE seg_id=? AND oculto IN (0, 2)", (seg_id,)).fetchall()
            con_aviso, pendientes = {r[0] for r in avs}, {r[0] for r in avs if r[1]}
            nuevo = {x["url"] for x in res if x["url"] not in pendientes and _motivo(c0, seg, {**x, "_ts": ts})}
            canales = _canales(seg)
            reenvio = {x["url"] for x in res if x["url"] in pendientes and _se_envia(canales, x)}    # los que se reenviarán
            candidatos = [x for x in res if x["url"] in nuevo or x["url"] in con_aviso]        # reenvio ⊂ con_aviso: va en el orden
        lista = motor.cfg.carga()
        por_tienda = {}
        orden = lambda x: (0 if x["url"] in nuevo else 1 if x["url"] in reenvio else 2, x["precio"])     # noqa: E731
        for x in sorted(candidatos, key=orden):         # lo nuevo, antes; luego lo que se reenvía; al final, lo que ya avisó
            if len(por_tienda.setdefault(x.get("tienda"), [])) < FICHAS_POR_AVISO:
                por_tienda[x.get("tienda")].append(x)
        progreso.fase(progreso.actual(), "Comprobando las fichas antes de avisar")
        def lee(xs):                      # las de una tienda, de una en una (a su ritmo); las tiendas, a la vez
            for x in xs:
                f = motor.ficha(x, lista)
                if f["agotado"] is not None:
                    x.pop("stock_desconocido", None)          # la ficha ya dice si queda
                if f["agotado"]:
                    x["agotado"] = True
                if f["preventa"]:
                    x["preventa"] = True
                if modo != "todos" and f["idioma"]:
                    x["idioma"], x["idioma_seguro"], x["idioma_verificado"] = f["idioma"], True, True
        with concurrent.futures.ThreadPoolExecutor(8) as ex:
            list(ex.map(lee, por_tienda.values()))
        with bd.conecta() as c:
            nuevos = _registra_avisos(c, seg, opc, modo, res, ts)
            caidas = tiendas_caidas(informe)
            n = len(solo_nuevos(nuevos))     # los reintentos de antes no son avisos nuevos
            estado = (f"{productos(res)}, {n} aviso{'' if n == 1 else 's'} nuevo{'' if n == 1 else 's'}"
                      + (f", {caidas} tienda{'' if caidas == 1 else 's'} sin respuesta" if caidas else ""))
            c.execute("UPDATE seguimientos SET ultima=?, estado=?, duracion=? WHERE id=?", (ts, estado, time.time() - ts, seg_id))
        envio = _envia_avisos(seg, nuevos, ts) if enviar else {}
        if enviar:
            # límites de Amazon con lo que de verdad vale: sin agotados, preventas (si no las quieres) ni otros idiomas
            envio = {**envio, **_avisa_limites(seg, [x for x in res if _vale(seg, opc, modo, x)])}
        return {"resultados": len(res), "avisos": solo_nuevos(nuevos), "envio": envio}, seg
    except Exception as e:
        # Se anota la revisión aunque falle: si no, el programador la repetiría cada minuto contra todas las tiendas
        # (una ráfaga así es lo que hace que una tienda bloquee tu conexión).
        with bd.conecta() as c:
            c.execute("UPDATE seguimientos SET ultima=?, estado=? WHERE id=?",
                      (time.time(), f"la revisión falló: {str(e)[:120] or e.__class__.__name__}", seg_id))
        raise


def _solo_enlace(host):
    t = next((t for t in motor.cfg.carga() if t["host"] == host), None)
    return bool(t and (t.get("manual") or motor.cfg.nunca(host)))


def _pegado_diferido(seg_id, host, enviar):
    if not _solo_enlace(host):            # la pasaste a automática mientras tanto: no se consulta por aquí
        return
    with bd.conecta() as c:
        seg = c.execute("SELECT * FROM seguimientos WHERE id=? AND activo=1", (seg_id,)).fetchone()
    if seg:
        from . import servicio
        with servicio.trabajo("pegado"):
            _avisa_pegados_en(dict(seg), host, enviar)


def avisa_pegados(host, enviar=True):
    """Lo que acabas de pegar de una tienda «solo enlace» pasa al momento por tus vigiladas activas y crea sus avisos, sin
    esperar a la próxima revisión. No consulta ninguna tienda: esa tienda no se consulta (solo devuelve lo pegado) y no
    se leen fichas. Devuelve el número de avisos nuevos."""
    if not _solo_enlace(host):            # nunca una tienda que se consulta en directo (sería una petición por vigilada)
        return 0
    with bd.conecta() as c:
        segs = [dict(r) for r in c.execute("SELECT * FROM seguimientos WHERE activo=1 ORDER BY id")]
    total = 0
    for seg in segs:
        with _cerrojo:          # si esa vigilada se está revisando, se hace al terminar (puede haber leído ya lo pegado)
            if seg["id"] in _en_curso:
                _pegados_pendientes.setdefault(seg["id"], set()).add(host)
                continue
        from . import servicio
        with servicio.trabajo("pegado"):
            total += _avisa_pegados_en(seg, host, enviar)
    return total


def _avisa_pegados_en(seg, host, enviar):
    """avisa_pegados para una vigilada. Devuelve el número de avisos nuevos."""
    opc = opciones_de(seg)
    if host in (opc.get("sin_tiendas") or []):       # esa tienda no la quieres en esta vigilada
        return 0
    busqueda = {k: v for k, v in opc.items() if k not in NO_SON_DE_BUSQUEDA}
    busqueda["abierta"] = False
    res, _ = motor.buscar(seg["consulta"], seg["incluir"], seg["excluir"], bool(seg["sin_agotados"]), [host],
                          seg["pmin"], seg["pmax"], seg["id"], castellano=bool(seg["castellano"]), **busqueda)
    res = [x for x in res if tipo_vale(opc, x["titulo"])]
    modo = motor.modo_idioma(bool(seg["castellano"]), opc.get("idioma"))
    ts = time.time()
    with bd.conecta() as c:
        nuevos = _registra_avisos(c, seg, opc, modo, res, ts)
    if enviar:
        _envia_avisos(seg, nuevos, ts)
    return len(solo_nuevos(nuevos))


ENVIO_ESTIMADO, GRATIS_ESTIMADO = 4.95, 50.0      # envío de una tienda de la que aún no se sabe


def _mejor_por_tienda(ofertas):
    """{tienda: {precio, url, titulo}}: la oferta más barata de este juego en cada tienda (para la compra conjunta)."""
    out = {}
    for x in ofertas:
        if not x.get("agotado") and (x["tienda"] not in out or x["precio"] < out[x["tienda"]]["precio"]):
            out[x["tienda"]] = {"precio": x["precio"], "url": x["url"], "titulo": x["titulo"]}
    return out


def compra_conjunta(grupos):
    """La forma más barata de comprar varios juegos de Mi lista a la vez, contando el envío de cada tienda con su «gratis
    desde» aplicado a lo que compras en ella. Prueba: cada juego donde sale más barato suelto, cada tienda que los tiene
    todos y cada pareja de tiendas (con 10 juegos y 30 tiendas son unos cientos de cuentas). Devuelve los planes, del
    más barato al más caro: [{total, envio, desconocido, pedidos: [{tienda, juegos: [...], subtotal, envio}]}]."""
    import itertools
    unicos = {}
    for p in mi_lista():
        if p["grupo"] not in set(grupos) or not p["por_tienda"]:
            continue
        u = unicos.setdefault(p["grupo"], {"grupo": p["grupo"], "por_tienda": {}})      # puede estar en dos vigiladas
        for h, o in p["por_tienda"].items():
            if h not in u["por_tienda"] or o["precio"] < u["por_tienda"][h]["precio"]:
                u["por_tienda"][h] = o
    lista = list(unicos.values())
    if not lista:
        return []
    tiendas_ = {t["host"]: t for t in motor.cfg.carga()}

    def coste(reparto):                    # reparto: {grupo: tienda}
        pedidos = {}
        for p in lista:
            h = reparto[p["grupo"]]
            pedidos.setdefault(h, []).append(p)
        total, envio_t, desconocido, out = 0.0, 0.0, [], []
        for h, ps in pedidos.items():
            sub = round(sum(p["por_tienda"][h]["precio"] for p in ps), 2)
            env = motor.envio_de(tiendas_.get(h, {}), sub)
            if env is None:                # sin dato: lo habitual (4,95 €, gratis desde 50 €), marcado como estimado
                desconocido.append(h)
                t = tiendas_.get(h, {})
                gratis = t.get("envio_gratis") if t.get("envio_gratis") is not None else (t.get("envio_auto") or {}).get("gratis_desde")
                env = ENVIO_ESTIMADO if sub < (gratis if gratis is not None else GRATIS_ESTIMADO) else 0.0
            total += sub + env
            envio_t += env
            out.append({"tienda": h, "subtotal": sub, "envio": env, "juegos": [
                {"grupo": p["grupo"], "titulo": p["por_tienda"][h]["titulo"], "precio": p["por_tienda"][h]["precio"],
                 "url": p["por_tienda"][h]["url"]} for p in ps]})
        return {"total": round(total, 2), "envio": round(envio_t, 2), "desconocido": desconocido,
                "pedidos": sorted(out, key=lambda o: -len(o["juegos"]))}

    planes = {}
    def prueba(reparto):
        if reparto and len(reparto) == len(lista):
            c = coste(reparto)
            planes[tuple(sorted((g, h) for g, h in reparto.items()))] = c
    prueba({p["grupo"]: min(p["por_tienda"], key=lambda h: p["por_tienda"][h]["precio"]) for p in lista})   # cada uno, el más barato
    todas = sorted({h for p in lista for h in p["por_tienda"]})
    for h in todas:                                                                                         # todo en una tienda
        if all(h in p["por_tienda"] for p in lista):
            prueba({p["grupo"]: h for p in lista})
    for a, b in itertools.combinations(todas, 2):                                                          # repartido entre dos
        if all(a in p["por_tienda"] or b in p["por_tienda"] for p in lista):
            prueba({p["grupo"]: min((h for h in (a, b) if h in p["por_tienda"]), key=lambda h: p["por_tienda"][h]["precio"])
                    for p in lista})
    return sorted(planes.values(), key=lambda c: c["total"])[:5]


def _desde(c, seg):
    """Desde cuándo cuentan los precios de una vigilada: su última revisión, o la última buena si la última falló."""
    if "falló" in (seg["estado"] or ""):
        return c.execute("SELECT COALESCE(MAX(ts), 0) FROM precios WHERE seg_id=?", (seg["id"],)).fetchone()[0]
    return (seg["ultima"] or 0) - 60


def nombre_de_grupo(seg, grupo):
    """El nombre de la vigilada si el grupo es su propia búsqueda (todas las variantes de ese juego juntas); si no, None."""
    if not seg or not grupo.startswith("f:"):
        return None
    return seg.get("nombre") or seg.get("consulta") if grupo[2:] == " ".join(motor.extract.normaliza(seg.get("consulta") or "").split()) else None


def _descartada(tienda):
    """Una web que la búsqueda abierta ya no admite (p. ej. un comparador): lo guardado de antes no cuenta como oferta."""
    from . import abierta
    return abierta.descartada(abierta._dominio("https://" + (tienda or "")))


def mi_lista():
    """Una línea por juego de cada vigilada: su mejor oferta ahora (con envío si se sabe), en cuántas tiendas está, lo más
    barato que se le ha visto y tu objetivo. Sale de la última revisión de cada vigilada y de lo pegado vigente: no
    consulta ninguna tienda."""
    from . import importar
    objs = motor.objetivos()
    tiendas_ = {t["host"]: t for t in motor.cfg.carga()}
    mias = _tus_tiendas()
    manuales = [h for h, t in tiendas_.items() if (t.get("manual") or motor.cfg.nunca(h)) and (t.get("activa", True) or t.get("bloqueo"))]
    ocultos = set(motor.ignorados())
    with bd.conecta() as c:
        segs = [dict(r) for r in c.execute("SELECT * FROM seguimientos WHERE activo=1 ORDER BY nombre")]
        # historial de cada vigilada (lo que ella ha visto, con sus filtros): para el «mínimo visto»
        hist_de = {s["id"]: [dict(r) for r in c.execute(
            "SELECT titulo, precio, tienda FROM precios WHERE seg_id=? AND agotado=0 AND preventa=0", (s["id"],))] for s in segs}
        filas_de = {s["id"]: [dict(r) for r in c.execute(
            "SELECT tienda, titulo, url, precio, agotado, preventa, ts FROM precios WHERE seg_id=? AND ts>=?",
            (s["id"], _desde(c, s)))] for s in segs if s["ultima"]}
    out = []
    for seg in segs:
        if seg["id"] not in filas_de:
            continue
        opc = opciones_de(seg)
        modo = motor.modo_idioma(bool(seg["castellano"]), opc.get("idioma"))
        pegado = [{**x, "tienda": h} for h in manuales if opc.get("segunda_mano") or tiendas_[h].get("tipo") != "segunda_mano"
                  for x in importar.vigentes(h, seg["consulta"])]
        pegado = [x for x in pegado if modo == "todos" or motor.permite(*motor.idioma_de(x["titulo"]), modo)]
        vivas = [x for x in filas_de[seg["id"]] if not _descartada(x["tienda"])]   # p. ej. comparadores
        hace = (time.time() - min((x["ts"] for x in vivas), default=time.time())) / 3600      # lo que dijo la ficha vale hasta la próxima revisión
        stock, idi = motor.stock_de_fichas([x["url"] for x in vivas], hace + motor.FICHA_HORAS), motor.idiomas_de_fichas([x["url"] for x in vivas])
        for x in vivas:                  # lo que dijo su ficha manda sobre el listado
            ago, pre = stock.get(x["url"], (None, None))
            x["agotado"], x["preventa"] = x["agotado"] or bool(ago), x["preventa"] or bool(pre)
        vivas = [x for x in vivas if modo == "todos" or x["url"] not in idi or motor.permite(idi[x["url"]], True, modo)]
        filas = [x for x in vivas + pegado if motor.clave_producto(x["titulo"]) not in ocultos]
        filas = [x for x in filas if cumple(seg, x["titulo"], x["precio"], x["tienda"])
                 and not (x.get("agotado") and seg["sin_agotados"]) and not (x.get("preventa") and not opc.get("preventas"))]
        if not filas:
            continue
        grupos = motor.grupos([x["titulo"] for x in filas], seg["consulta"], opc.get("alguna", ""), vigilada=True)
        filas, grupos = [x for x, g in zip(filas, grupos) if not g["oculto"]], [g for g in grupos if not g["oculto"]]
        if not filas:
            continue
        h = [x for x in hist_de[seg["id"]] if not _descartada(x["tienda"]) and cumple(seg, x["titulo"], x["precio"], x["tienda"])]
        minimos, vistos = {}, {}
        for x, g in zip(h, motor.grupos([x["titulo"] for x in h], seg["consulta"], opc.get("alguna", ""), vigilada=True)):
            minimos[g["grupo"]] = min(minimos.get(g["grupo"], x["precio"]), x["precio"])
            vistos.setdefault(g["grupo"], []).append(x["precio"])
        por = {}
        for x, g in zip(filas, grupos):
            envio = motor.envio_de(tiendas_.get(x["tienda"], {}), x["precio"])
            x = {**x, "envio": envio, "total": round(x["precio"] + (envio or 0), 2), "grupo": g["grupo"]}
            por.setdefault(g["grupo"], {}).setdefault(x["url"], x)       # una oferta por enlace
        for grupo, ofertas in por.items():
            o = sorted(ofertas.values(), key=lambda x: (bool(x.get("agotado")), x["total"] if opc.get("con_envio") else x["precio"]))
            ks = [k for x in o if (k := motor.clave_objetivo({"grupo": grupo, "titulo": x["titulo"]}, objs))]
            k = next((k for k in ks if not k.startswith("f:")), ks[0] if ks else None)
            obj = objs[k]["precio"] if k else None
            out.append({"seg_id": seg["id"], "vigilada": seg["nombre"], "activa": bool(seg["activo"]), "grupo": grupo,
                        "titulos": [x["titulo"] for x in o], "mejor": o[0], "ofertas": len(o), "nombre_grupo": nombre_de_grupo(seg, grupo),
                        "tiendas": len({x["tienda"] for x in o}), "minimo": min(minimos.get(grupo, o[0]["precio"]), o[0]["precio"]),
                        "mediana": statistics.median(vistos[grupo]) if len(vistos.get(grupo, [])) >= 5 else None,
                        "objetivo": obj if obj is not None else objetivo_de(seg), "objetivo_propio": obj is not None, "objetivo_clave": k or grupo,
                        "con_envio": bool(opc.get("con_envio")), "revisada": seg["ultima"],
                        "fuera_lista": _host(o[0]["tienda"]) not in mias,
                        "por_tienda": _mejor_por_tienda(o)})
    return out


def _host(t):
    return motor.cfg.sin_www(t)


def _tus_tiendas(referencia=False):
    """Las tiendas de tu lista (sin «www.»). referencia=True: solo las que sirven para comparar el precio de un juego
    nuevo (activas, o bloqueadas con lo pegado, y que no son de segunda mano)."""
    return {_host(t["host"]) for t in motor.cfg.carga()
            if not referencia or ((t.get("activa", True) or t.get("bloqueo")) and t.get("tipo") != "segunda_mano")}


def tiendas_caidas(informe):
    """Tiendas que no respondieron (la búsqueda abierta no es una tienda)."""
    return sum(1 for h, i in informe.items() if i.get("caida") and h != "Búsqueda abierta")


def _avisa_limites(seg, res):
    """Telegram (o correo) solo si hay un cambio de límites: Amazon baja de su mínimo histórico o sube de su máximo (camelcamelcamel).
    Ya no se manda un resumen en cada revisión: si no ha cambiado nada, no se manda nada."""
    from . import referencia
    canales = _canales(seg)
    if not canales:
        return {}
    cambios = referencia.limites_de(res)
    if not cambios:
        return {}
    envio = notifica.envia(canales, f"BuscaTron · {seg['nombre']} · cambio de límites", "\n\n".join(referencia.texto_limite(x) for x in cambios))
    if any(v is None for v in envio.values()):          # llegó por algún canal: no se repite
        referencia.marca_limites(cambios)
    return {"limites": [x["titulo"] for x in cambios], **envio}


def euros(v):
    return f"{v:.2f}".replace(".", ",") + " €"


def _nombres():
    return {t["host"]: t.get("nombre") or motor.cfg.sin_www(t["host"]) for t in motor.cfg.carga()}


def productos(res):
    """«3 productos (10 ofertas)»: las mismas palabras que la página y el bot."""
    p, o = len(agrupa(res)), len(res)
    return f"{p} producto{'' if p == 1 else 's'} ({o} oferta{'' if o == 1 else 's'})"


def agrupa(items):
    """Agrupa por producto (la clave «grupo» del motor), cada grupo del más barato al más caro, los grupos por su mejor precio."""
    g = {}
    for x in items:
        g.setdefault(x.get("grupo") or x["url"], []).append(x)
    grupos = [sorted(v, key=lambda x: x["precio"]) for v in g.values()]
    return sorted(grupos, key=lambda v: v[0]["precio"])


def linea_grupo(g, con_motivo=False, nombres=None, otras=3):
    """«Título · 36,50 € en Bixoto (−19 % sobre su precio de mercado)», el motivo del aviso, el enlace y hasta `otras`
    tiendas más."""
    nombres = nombres or _nombres()
    x = g[0]
    partes = [f"{x['titulo']}\n{euros(x['precio'])} en {nombres.get(x.get('tienda'), x.get('tienda', ''))}"
              + (f" (−{x['descuento']} % sobre su precio de mercado, {euros(x['pvp'])})" if x.get("descuento") else "")]
    if con_motivo and x.get("motivo"):
        partes.append(x["motivo"])
    partes.append(x["url"])
    if len(g) > 1:
        lista = ", ".join(f"{euros(o['precio'])} en {nombres.get(o.get('tienda'), o.get('tienda', ''))}" for o in g[1:1 + otras])
        partes.append("También: " + lista + (f" y {len(g) - 1 - otras} más" if len(g) > 1 + otras else ""))
    return "\n".join(partes)


OTRAS_EN_AVISO = 3         # en un aviso por Telegram, de cada producto se nombran su oferta y estas otras tiendas
MAX_RESUMEN = 30           # productos por resumen; Telegram lo trocea si no cabe en un mensaje


def resumen(seg, opc, modo, res, informe, ofertas=3):
    """Mensaje de una revisión sin avisos nuevos: cada producto que cumple la búsqueda (del más barato al más caro) con
    sus `ofertas` ofertas más baratas."""
    grupos = agrupa([x for x in res if _vale(seg, opc, modo, x)])
    caidas = tiendas_caidas(informe)
    lineas = [f"Sin avisos nuevos. Revisados {productos(res)}" + (f" ({caidas} tiendas sin respuesta)" if caidas else "") + "."]
    if grupos:
        nombres = _nombres()
        lineas.append(f"{'Tu producto' if len(grupos) == 1 else f'Tus {len(grupos)} productos'} y sus {ofertas} ofertas más baratas:")
        lineas += [linea_grupo(g, nombres=nombres, otras=ofertas - 1) for g in grupos[:MAX_RESUMEN]]
        if len(grupos) > MAX_RESUMEN:
            lineas.append(f"… y {len(grupos) - MAX_RESUMEN} productos más en BuscaTron")
    else:
        lineas.append("Ningún producto cumple ahora tu búsqueda.")
    return "\n\n".join(lineas)


def tipo_vale(opciones, titulo):
    """¿Es de un tipo que la vigilada quiere? Sin tipos marcados (o con todos), vale cualquiera."""
    t = opciones.get("tipos") or []
    return not t or motor.tipo_de(titulo) in t


def cumple(seg, titulo, precio=None, tienda=None):
    """¿Este resultado guardado cumple los filtros ACTUALES de la vigilada (su búsqueda, «Solo títulos con», «Descarta», «al menos
    una de estas» y el rango de precio)? Los resultados de la última revisión se guardan tal cual salieron entonces: si luego se
    editan los filtros, hay que volver a pasarlos por ellos al leerlos, no esperar a la siguiente revisión.
    `seg`: la fila de la vigilada (con «opciones» como texto JSON o ya como dict)."""
    ex = motor.extract
    n = ex.normaliza(titulo)
    opciones = seg["opciones"] if isinstance(seg.get("opciones"), dict) else opciones_de(seg)
    palabras = ex.normaliza(f"{seg.get('consulta') or ''} {seg.get('incluir') or ''}").split()
    frases = [f for f in (ex.normaliza(x).strip() for x in (opciones.get("alguna") or "").split(",")) if f]
    if not all(ex.encaja(n, w) for w in palabras):
        return False
    if tienda and tienda in (opciones.get("sin_tiendas") or []):     # tienda que no quieres en esta vigilada
        return False
    if tienda and not motor.solo_juego(tienda, titulo, seg.get("consulta") or ""):
        return False
    if motor.es_no_juego(titulo) or not tipo_vale(opciones, titulo):
        return False
    if any(ex.encaja(n, w) for w in ex.normaliza(seg.get("excluir") or "").split()):
        return False
    if frases and not any(ex.encaja(n, f) for f in frases):
        return False
    if precio is not None and ((seg.get("pmin") is not None and precio < seg["pmin"]) or (seg.get("pmax") is not None and precio > seg["pmax"])):
        return False
    return True


def filtro_historial(seg_id):
    """Para el historial abierto desde una vigilada (Mi lista, Avisos): una función que deja de una lista de precios solo
    lo que esa vigilada contaría como su juego, con las mismas reglas que Mi lista: sus palabras («Solo títulos con»,
    «Descarta»…), el idioma, sin productos ocultados (🚫) ni webs descartadas. Sin su rango de precio: el historial
    tiene que poder enseñar que estuvo más caro. None si no hay tal vigilada."""
    try:
        with bd.conecta() as c:
            fila = c.execute("SELECT * FROM seguimientos WHERE id=?", (int(seg_id),)).fetchone()
    except (ValueError, TypeError, OverflowError):
        return None
    if not fila:
        return None
    seg = dict(fila)
    seg["opciones"] = opciones_de(seg)          # una vez, no en cada fila
    modo = motor.modo_idioma(bool(seg["castellano"]), seg["opciones"].get("idioma"))
    ocultos = set(motor.ignorados())

    def filtra(filas):
        idi = motor.idiomas_de_fichas([f["url"] for f in filas]) if modo != "todos" else {}
        vale = {}
        out = []
        for f in filas:
            k = (f["titulo"], f["tienda"])
            if k not in vale:
                vale[k] = (not _descartada(f["tienda"]) and motor.clave_producto(f["titulo"]) not in ocultos
                           and cumple(seg, f["titulo"], None, f["tienda"]))
            if not vale[k]:
                continue
            if modo != "todos" and not (motor.permite(idi[f["url"]], True, modo) if f["url"] in idi
                                        else motor.permite(*motor.idioma_de(f["titulo"]), modo)):
                continue
            out.append(f)
        return out
    return filtra


def _fuera_de_objetivo(seg, aviso):
    """¿Aviso «por debajo de tu objetivo» que ya no lo está porque bajaste el objetivo (39 → 38: el de 38,65 € sobra)?"""
    m = aviso["motivo"] or ""
    de_objetivo = "por debajo de tu objetivo de" in m or m.startswith("≤ tu objetivo")       # el segundo, de versiones antiguas
    precio = aviso["precio"]
    final = re.match(r"cuesta ([\d.,]+) € con envío", m)
    if final:
        precio = float(final.group(1).replace(",", "."))
    return (de_objetivo and "para este producto" not in m and objetivo_de(seg) is not None
            and precio > objetivo_de(seg) + 0.005)


def limpia_avisos_por_filtros(seg_id):
    """Quita los avisos de esa vigilada que ya no cumplen sus filtros (se llama al editarla y guardar). Devuelve cuántos."""
    with bd.conecta() as c:
        fila = c.execute("SELECT * FROM seguimientos WHERE id=?", (seg_id,)).fetchone()
        if not fila:
            return 0
        seg = dict(fila)
        filas = c.execute("SELECT id, titulo, precio, tienda, motivo, oculto FROM avisos WHERE seg_id=?", (seg_id,)).fetchall()
        malos = [r["id"] for r in filas if not cumple(seg, r["titulo"], None, r["tienda"])]
        # fuera del precio nuevo: deja de verse (oculto=2); si vuelves a cambiarlo, reaparece en la siguiente revisión sin mandártelo otra vez
        fuera = [r["id"] for r in filas if r["id"] not in malos and not r["oculto"] and not cumple(seg, r["titulo"], r["precio"], r["tienda"])]
        # por encima del objetivo nuevo: se ocultan (no se borran), así se recuerda que ya avisó y no se repite si vuelves a subirlo
        caros = [r["id"] for r in filas if r["id"] not in malos + fuera and not r["oculto"] and _fuera_de_objetivo(seg, r)]
        c.executemany("DELETE FROM avisos WHERE id=?", [(i,) for i in malos])
        c.executemany("UPDATE avisos SET oculto=2 WHERE id=?", [(i,) for i in fuera])
        c.executemany("UPDATE avisos SET oculto=3 WHERE id=?", [(i,) for i in caros])     # los oculta BuscaTron, no tú
    return len(malos) + len(fuera) + len(caros)


def cubren(titulo, precio=None):
    """Nombres de las vigiladas activas que encontrarían este producto (aproximado: por las palabras de su búsqueda y sus
    filtros). Sirve para avisar de que un objetivo 🎯 no avisará si ninguna vigilada busca ese producto."""
    return [s["nombre"] for s in lista() if s["activo"] and cumple(s, titulo, precio)]


def pendientes(ahora=None):
    ahora = ahora or time.time()
    return [s["id"] for s in lista() if s["activo"] and ahora - s["ultima"] >= s["cada_horas"] * 3600]
