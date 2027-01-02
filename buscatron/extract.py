"""Extractor genérico de productos: enlaces cuyo texto encaja con la búsqueda y el primer precio
vigente de su tarjeta (dentro del enlace o justo después, antes del siguiente producto)."""
import html as _html
import json
import re
import unicodedata
from html.parser import HTMLParser
from urllib.parse import parse_qsl, urlencode, urljoin, urlparse, urlsplit, urlunparse

# «1.299 €» y «2.500€» llevan punto de miles (antes se leían 299 y 500); «29.99 €» y «1.50 €», punto decimal.
PRECIO = re.compile(r"(?<![\d.,])(\d{1,3}(?:\.\d{3})+(?:,\d{1,2})?|\d+,\d{1,2}|\d+(?:\.\d{1,2})?)\s*(?:€|eur(?:os?)?\b)", re.I)   # «eur» entero: «2 Europa» no es un precio
NUM_SUELTO = re.compile(r"\d{1,3}(?:\.\d{3})+(?:,\d{1,2})?|\d+(?:[.,]\d{1,2})?")   # «<b>12,6</b> €»: el número y el € en trozos distintos
ENTERO_SUELTO = re.compile(r"(\d{1,3}(?:\.\d{3})+|\d+)(,?)")                  # «29<sup>99</sup> €», «29,<sup>99</sup> €»: los euros…
CENTIMOS = re.compile(r"([.,]?)(\d{2})(?=\s*(?:€|eur(?:os?)?\b|$))", re.I)      # …y sus céntimos en otro elemento
CLASE_CENTIMOS = re.compile(r"(?<![a-z])(?:cents?|c[eé]ntimos?|decimals?|fraction)(?![a-z])", re.I)      # no «text-center»
PIE_TARJETA = re.compile(r"card|product|item", re.I)
ANTES_DEL_DESCUENTO = re.compile(r"\s*[-−–]\s*\d+(?:[.,]\d+)?\s*%\s*=")   # «15,75 € - 20% = 12,6 €»: el primero ya no vale
PRECIO_ANTES = re.compile(r"(?:€|\beur(?:os?)?\b)\s*(\d{1,3}(?:\.\d{3})+(?:,\d{1,2})?|\d+(?:[.,]\d{1,2})?)", re.I)
MILES = re.compile(r"\d{1,3}(?:\.\d{3})+")
# Cantidades en € que no son el precio del producto: lo que ahorras y el mínimo para el envío gratis.
NO_ES_PRECIO_ANTES = re.compile(r"(?:\bahorr\w*|(?:env[ií]os?|portes)\b[^€\d]{0,30}?(?:desde|a partir de|m[aá]s de|superiores? a))\s*:?\s*$", re.I)
NO_ES_PRECIO_DESPUES = re.compile(r"\s*(?:de\s+)?(?:descuento|dto\b|de ahorro|menos\b)", re.I)


def precios_en(d):
    """Precios de un trozo de texto, sin descuentos («-2,59 €», «Ahorra 5 €», «10 € de descuento»), sin el mínimo del envío
    gratis, sin el precio de antes de un «- 20% =» y sin leer dos veces el mismo «€» («29,95 € 2 jugadores» no son 2 €)."""
    out, usados = [], []
    for rx in (PRECIO, PRECIO_ANTES):
        for m in rx.finditer(d):
            if rx is PRECIO_ANTES and any(a <= m.start() < b for a, b in usados):
                continue
            if rx is PRECIO:
                usados.append(m.span())          # su «€» ya es suyo, aunque no sea un precio que valga
            antes = d[:m.start()]
            if antes.rstrip().endswith(("-", "−", "–")) or NO_ES_PRECIO_ANTES.search(antes) or NO_ES_PRECIO_DESPUES.match(d, m.end()):
                continue
            if rx is PRECIO and ANTES_DEL_DESCUENTO.match(d, m.end()):
                continue
            v = precio_texto(m.group(1))
            if v:
                out.append(v)
    return out


def precio_texto(s):
    """Número de un precio escrito en la página: «1.299» son mil doscientos noventa y nueve; «29,99» o «29.99», decimales."""
    s = str(s).strip()
    return a_numero(s.replace(".", "") if MILES.fullmatch(s) else s)
TACHADO_PARTES = {"old", "regular", "before", "compare", "was", "strike", "strikethrough", "through", "tachado", "tachada", "antes",
                  "original", "msrp", "saving", "savings", "ahorro", "ahorras", "reduction", "rebaja"}
# El de antes, o el único que hay si no está rebajado: «regular-price»; «importe3PVPIniSinDTO» (Generación X)
SIN_DTO = re.compile(r"sin[\s_-]*(?:dto|descuento)", re.I)
PRECIO_REGULAR = re.compile("regular|" + SIN_DTO.pattern, re.I)


def une(base, href):
    """La dirección completa de un enlace, o «» si está mal escrita («http://[contacto»): un enlace roto no estropea la página."""
    try:
        u = urljoin(base, href or "")
        urlsplit(u)
        return u
    except ValueError:
        return ""


def es_tachado(attrs):
    """¿Es un precio tachado (el anterior)? Se comparan palabras completas de la clase («a-text-bold» no es «old»),
    además de style=line-through y el atributo data-a-strike de Amazon."""
    cls = re.sub(r"([a-z])([A-Z])", r"\1 \2", attrs.get("class", "") or "")
    return (bool({p.lower() for p in re.findall(r"[A-Za-z]+", cls)} & TACHADO_PARTES)
            or SIN_DTO.search(cls) or attrs.get("data-a-strike") == "true" or "line-through" in (attrs.get("style", "") or ""))
OCULTO = re.compile(r"display\s*:\s*none|visibility\s*:\s*hidden", re.I)
VACIAS = {"area", "base", "br", "col", "embed", "hr", "img", "input", "link", "meta", "source", "track", "wbr"}
RESERVA = re.compile(r"reserva|en reposici[oó]n", re.I)
AGOTADO = re.compile(r"(?<!casi )agotad|en reposici[oó]n|vuelva a estar disponible|sin existencias|no hay existencias|sin stock|no disponible|out of stock|sold.?out|fuera de stock", re.I)
PREVENTA = re.compile(r"pre-?venta|pre-?order|lanzamiento aproximado|pr[oó]ximamente|pr[oó]xima aparici[oó]n|fecha (?:de salida|prevista)|disponible a partir", re.I)
ESTADO = re.compile(r"\b(precintado|sin abrir|sin estrenar|como nuevo|seminuevo|reacondicionado|nuevo|muy bueno|buen estado|bueno|aceptable|usado|segunda mano|para piezas|ha sido utilizado)\b", re.I)
def normaliza_simple(t):
    return re.sub(r"[^a-z0-9 ]+", " ", t.lower()).strip()


PAGINA = re.compile(r"(?:[?&/](?:page|p|pagina|pag|pg|pageno|pagenumber|start|offset|from|desde)[=/-]?\d+)|/page/\d+|/pagina-?\d+", re.I)
CLAVE_PAGINA = re.compile(r"p|pg|pag\w*", re.I)                 # page, pagina, pagSel…
# Listados que cargan más al bajar, sin enlace a la página siguiente: lo que dicen de cuántos hay. Dado Crítico («Has visto 32 de 114
# productos»), Ludus Belli (data-last-page="6") y Mazvigo ("hasNextPage":true). Las tres aceptan «page=2».
QUEDAN = re.compile(r"has visto (\d+) de (\d+)|data-last-page=\"(\d+)\"|hasNextPage\\?\":(true)\b", re.I)
SIGUIENTE_TEXTO = {"siguiente", "next", ">", "»", "›", "pagina siguiente", "siguiente »", "siguiente >", "next »", "next >", "→"}
SIGUIENTE_NORM = {n for n in (normaliza_simple(t) for t in SIGUIENTE_TEXTO) if n}


SIGLAS = re.compile(r"(?<![a-z0-9])(?:[a-z]\.){2,}[a-z]?(?![a-z0-9])")      # «s.h.i.e.l.d.», «a.i.m.»


def normaliza(texto):
    t = unicodedata.normalize("NFKD", texto.lower())
    t = "".join(c for c in t if not unicodedata.combining(c))
    t = SIGLAS.sub(lambda m: m.group(0).replace(".", ""), t)       # unas siglas con puntos son una palabra: «shield»
    return re.sub(r"[^a-z0-9 ]+", " ", t)


def encaja(n, w):
    """¿El texto normalizado n contiene w empezando en una palabra? «carta» encaja en «cartas», pero «vantage» no en
    «advantage». También vale escrito junto o separado: «spider man» y «spiderman»."""
    w = w.strip()
    if not w:
        return True
    if re.search(r"(?<![a-z0-9])" + re.escape(w), n):
        return True
    junto, objetivo, pos, inicios = n.replace(" ", ""), w.replace(" ", ""), 0, []
    for p in n.split():
        inicios.append(pos)
        pos += len(p)
    return any(junto.startswith(objetivo, i) for i in inicios)


SEGUIMIENTO = re.compile(r"^(utm_.*|srsltid|gclid|fbclid|msclkid|igshid|mc_[a-z]+|ref|ref_|referrer|dib|dib_tag|qid|sr|crid|sprefix|keywords|pd_rd_.*|pf_rd_.*|content-id|psc|th|spLa|smid|"
                         r"_pos|_sid|_ss|_psq|_psid|queryid|objectid|indexname|search_query|results)$", re.I)      # Shopify, Algolia y PrestaShop: cómo llegaste a la ficha
ASIN = re.compile(r"/(?:dp|gp/product|gp/aw/d)/([A-Z0-9]{10})(?:[/?]|$)")


def limpia_url(url):
    """Dirección canónica de un producto: sin códigos de seguimiento que cambian en cada visita. Así un mismo producto es
    siempre la misma dirección (historial, mínimo histórico y avisos sin repetir). Amazon: /dp/ASIN."""
    u = urlparse(url)
    if u.netloc.startswith(("www.amazon.", "amazon.")):
        m = ASIN.search(u.path)
        if m:
            return f"{u.scheme}://{u.netloc}/dp/{m.group(1)}"
    q = [(k, v) for k, v in parse_qsl(u.query, keep_blank_values=True) if not SEGUIMIENTO.match(k)]
    return urlunparse((u.scheme, u.netloc, re.sub(r"/ref=[^/?#]*", "", u.path), u.params, urlencode(q), u.fragment))


def titulo_desde_url(url):
    """Título legible a partir del último tramo de la dirección (respaldo si la web recorta el título)."""
    seg = urlparse(url).path.rstrip("/").split("/")[-1]
    seg = re.sub(r"\.html?$", "", seg)
    seg = re.sub(r"^\d+-|(?:-id)?-\d+$", "", seg)      # «…-expansion-id-040010799» (Generación X)
    t = seg.replace("-", " ").strip()
    return t[:1].upper() + t[1:]


# Textos de botones e imágenes que algunas tiendas meten en el enlace del producto, delante del nombre (Kaufland:
# «Añadir el producto a la lista de favoritos Imagen del producto de Marvel Champions… Marvel Champions…»).
DELANTE = re.compile(r"^(?:\s*(?:añadir (?:el producto )?a (?:la lista de )?(?:favoritos|deseos)|imagen del producto(?: de)?)\s*)+", re.I)


# Avisos de la tienda pegados al nombre: «Oferta Online X», «-10% X», «X -12 % Agotado», «¡Oferta! X 0 de 5» (sus estrellas). UGI pone antes el de
# la foto: «ugi games toys … juego cartas ES NUEVO X»
ADORNO_ANTES = re.compile(r"^\s*(?:¡oferta!|oferta online\b|.*\bes nuevo\b|\(?-\s?\d{1,2}\s?%\)?|\d[.,]\d\s?\(\d+\))\s*", re.I)
ADORNO_DETRAS = re.compile(r"\s*(?:\(?-\s?\d{1,2}\s?%\)?|¡oferta!|\b(?:0|\d[.,]\d\d) de 5|\b(?:producto |casi )?(?:agotado|sin stock|fuera de stock)|\breserva\. env[ií]o en \d+ a \d+ d[ií]as)\s*$", re.I)
AGOTADO_TITULO = re.compile(r"^\s*(?:producto agotado|agotado|sin stock|fuera de stock)\b|(?<!casi )\b(?:agotado|sin stock|fuera de stock)\s*$", re.I)

COMPRAR = re.compile(r"^\s*comprar\s+(.{4,}?)(?:\s+barato|\s+al mejor precio\b.*)?\s*$", re.I)      # para los buscadores: «Comprar X Barato»


def sin_adornos(t):
    """El nombre sin esos avisos. Si no queda nada más, tal cual."""
    antes, x = None, COMPRAR.sub(r"\1", t)
    while x != antes:
        antes, x = x, ADORNO_DETRAS.sub("", ADORNO_ANTES.sub("", x))
    return x.strip() or t


def limpia_titulo(t):
    """Zacatrus mete en el enlace el nombre dos veces y sus precios: «Hulk Hulk 16,95 € Club -10% 15,26 € ?» → «Hulk».
    Solo si el nombre se repite y detrás no hay nada o empieza un precio: cualquier otro título queda igual."""
    t = sin_adornos(DELANTE.sub("", t).strip() or t)
    m = re.match(r"^(.{4,}?)\s+\1(?:\s+(?=\d)|\s*$)", t)
    if m and (not t[m.end():].strip() or PRECIO.match(t[m.end():].strip())):
        return m.group(1)
    return _sin_repeticion(t)


def _sin_repeticion(t):
    """Aquí Mejor repite el nombre con la marca entre medias: «ASMODEE JUEGO DE MESA … EVOLUCIÓN ASMODEE ASMODEE JUEGO DE
    MESA … EVOLUCIÓN» → «ASMODEE JUEGO DE MESA … EVOLUCIÓN». Solo si las 5 primeras palabras vuelven a empezar más adelante."""
    w = t.split()
    n = [normaliza(x).strip() for x in w]
    for i in range(5, len(w) - 4):
        if n[i:i + 5] == n[:5]:
            corte = w[:i]
            while len(corte) > 5 and n[len(corte) - 1] == n[0]:      # la marca suelta que queda delante de la repetición
                corte = corte[:-1]
            return " ".join(corte)
    return t


URL_SUELTA = re.compile(r"(?:https?:)?//\S+")


def titulo_de_tarjeta(t, palabras=()):
    """El nombre del producto cuando el enlace envuelve toda la tarjeta (Outlet-PC: «https://…jpg https://…jpg Producto
    nuevo 49,99 € 89,00 € Talla: 45 - Under Armour…»): sin direcciones de imágenes y, si hay precios dentro, el trozo más
    largo entre ellos que siga conteniendo la búsqueda. Un título normal queda igual."""
    t = " ".join(URL_SUELTA.sub(" ", t).split())
    if not PRECIO.search(t) or "Estado:" in t:      # Vinted lleva sus precios al final y se trata aparte
        return t
    trozos = [" ".join(x.split()).strip(" -–·|:") for x in PRECIO.split(t)[::2]]       # split con grupo: los números van en medio
    buenos = [x for x in trozos if len(x) >= 4 and all(encaja(normaliza(x), w) for w in palabras)]
    return max(buenos, key=len) if buenos else t


def a_numero(s):
    s = str(s).strip()
    if "," in s:
        s = s.replace(".", "").replace(",", ".")
    try:
        return float(s)
    except ValueError:
        return None


# Enlaces a archivos (fotos de la galería, PDF): llevan el nombre del producto en su «alt», pero no son su ficha.
ARCHIVO = re.compile(r"\.(?:jpe?g|png|webp|gif|avif|svg|bmp|pdf)$|/wp-content/uploads/", re.I)

# WooCommerce repite el precio tachado en un texto para lectores de pantalla, fuera del tachado: «El precio original era: 16,95 €.»
ERA = re.compile(r"(?:precio original era|original price was|preu original era|prezo orixinal era)\s*:?\s*(?:€\s*)?\d(?:[\d.,]*\d)?(?:\s*€)?", re.I)


class _Parser(HTMLParser):
    def __init__(self, base):
        super().__init__(convert_charrefs=True)
        self.base = base
        # ("a", href, texto, precios_dentro, textos_dentro, indice_inicio) | ("p", valor) | ("x", texto)
        self.eventos = []
        self.fotos, self.nombres = [], set()      # enlaces que son solo una foto, y los nombres que se leen: ver _nombre_de_la_foto
        self.siguiente = {1: None}            # rel="next": el más fiable
        self._sig_texto, self._sig_clase = [], []   # enlaces «Siguiente» por su texto / por su clase CSS
        self._numeros = []                    # enlaces cuyo texto es solo un número («2», «02»)
        self._a = None
        self._tachado = 0
        self._suelto = None     # número sin € del trozo de texto anterior
        self._entero = None     # los euros del trozo anterior, por si los céntimos van en otro elemento
        self._es_cent = False   # ¿el último elemento abierto es el de los céntimos (<sup>, class="cents"…)?
        self._regular = 0       # dentro de un «regular-price»: el precio de antes o, si la tarjeta no tiene otro, el suyo
        self._oculto = 0
        self._pila = []
        self._skip = 0

    def _candidato_siguiente(self, nivel, href, palabra=False):
        h = une(self.base, href)
        if not h or not href or href.startswith(("#", "javascript")) or h == self.base:
            return
        if nivel == 1:
            self.siguiente[1] = self.siguiente[1] or h
        else:
            if nivel == 2:
                self._sig_texto.append((h, palabra))
            else:
                self._sig_clase.append(h)

    def elegir_siguiente(self):
        """rel=next; si no, un enlace con texto «Siguiente»; si no, uno por clase CSS que tenga pinta de paginación
        (así no se confunde con los botones de un carrusel de productos)."""
        if self.siguiente[1]:
            ruta, _, q = self.siguiente[1].partition("?")
            return ruta + "?" + q.replace("?", "&") if "?" in q else self.siguiente[1]     # Goblin Trader: «?s=catan?page=2»
        for h in [h for h, _ in self._sig_texto] + self._sig_clase:      # con dirección de paginación
            if PAGINA.search(h):
                return h
        return next((h for h, palabra in self._sig_texto if palabra), None) or self._por_numero()   # la palabra «Siguiente», no un símbolo

    def _por_numero(self):
        """Paginación solo con números (Athenea's Hobby, Comic Stores): el enlace que lleva a esta misma página con el número siguiente."""
        b = urlsplit(self.base)
        aqui = dict(parse_qsl(b.query))
        for n, h in self._numeros:
            u = urlsplit(h)
            for k, v in parse_qsl(u.query) if (u.netloc, u.path) == (b.netloc, b.path) else ():
                if CLAVE_PAGINA.fullmatch(k) and v == str(n) and str(aqui.get(k, 1)) == str(n - 1):
                    return h
        return None

    def handle_starttag(self, tag, attrs):
        a = dict(attrs)
        if tag in ("script", "style", "noscript"):
            self._skip += 1
        marca = bool(tag in ("del", "s", "strike") or es_tachado(a))
        regular = marca and tag not in ("del", "s", "strike") and not es_tachado({**a, "class": PRECIO_REGULAR.sub("", a.get("class") or "")})
        oculto = bool("hidden" in a or OCULTO.search(a.get("style", "") or ""))
        self._es_cent = tag == "sup" or bool(CLASE_CENTIMOS.search(a.get("class") or ""))
        if tag == "footer" and not PIE_TARJETA.search(a.get("class") or "") and [t for t, *_ in self._pila] in (["html", "body"], ["body"]):
            self.eventos.append(("fin",))         # el pie de la página (cuelga de ella), no el de una tarjeta: ahí ya no hay productos
        if tag not in VACIAS:
            self._pila.append((tag, marca, oculto, regular))
            self._tachado += marca
            self._oculto += oculto
            self._regular += regular
        if tag == "link" and "next" in (a.get("rel") or "").lower().split():
            self._candidato_siguiente(1, a.get("href"))
        if tag == "a" and a.get("href") and une(self.base, a["href"]):
            etiquetas = " ".join(a.get(k, "") or "" for k in ("class", "aria-label", "title"))
            self._a = {"href": une(self.base, a["href"]), "raw": a["href"], "txt": [], "alt": [], "title": a.get("title") or "", "p": [], "x": [], "r": [],
                       "ini": len(self.eventos), "rel_next": "next" in (a.get("rel") or "").lower().split(),
                       "clase_next": bool(re.search(r"\bnext\b|siguiente", etiquetas, re.I))}
        if tag == "img" and self._a is not None and a.get("alt"):
            self._a["txt"].append(a["alt"])
            self._a["alt"].append(a["alt"])
        if a.get("itemprop") == "price" and a.get("content") and not self._tachado:    # precio de los microdatos (el bueno)
            v = a_numero(a["content"])
            if v:
                self._precio(v)
        if a.get("itemprop") == "availability" and a.get("content"):                  # stock de los microdatos
            disp = a["content"].lower()
            if any(k in disp for k in ("outofstock", "soldout", "discontinued")):
                self.eventos.append(("x", "Agotado"))
            elif any(k in disp for k in ("preorder", "presale")):
                self.eventos.append(("x", "Preventa"))

    def handle_endtag(self, tag):
        if tag in ("script", "style", "noscript") and self._skip:
            self._skip -= 1
        if tag in VACIAS:
            return
        self._es_cent = False
        while any(t == tag for t, *_ in self._pila):       # un cierre suelto, de algo que no está abierto, no cierra nada
            t, marca, oculto, regular = self._pila.pop()
            self._tachado -= marca
            self._oculto -= oculto
            self._regular -= regular
            if t == tag:
                break
        if tag == "a" and self._a is not None:
            a = self._a
            txt = " ".join(a["txt"]).strip() or a["title"]
            titulo = " ".join(a["title"].split())
            corto = txt.rstrip(".… ").lower()
            if txt.endswith(("...", "…")) and len(titulo) > len(corto) and titulo.lower().startswith(corto):
                txt = titulo   # la web recorta el texto del enlace, pero el title está completo
            elif txt.endswith(("...", "…")) and normaliza(titulo_desde_url(a["href"])).strip().startswith(normaliza(corto).strip() or "?"):
                txt = titulo_desde_url(a["href"])        # Ludosaurus: «Silk Pack de Héroe Marvel...» → /3254-silk-pack-de-heroe-marvel-champions.html
            txt = " ".join(txt.split())
            if a["rel_next"]:
                self._candidato_siguiente(1, a["raw"])
            elif txt.strip() in SIGUIENTE_TEXTO or (normaliza(txt).strip() and normaliza(txt).strip() in SIGUIENTE_NORM):
                self._candidato_siguiente(2, a["raw"], palabra=bool(normaliza(txt).strip()))
            elif a["clase_next"]:
                self._candidato_siguiente(3, a["raw"])
            elif txt.isdecimal():
                self._numeros.append((int(txt), a["href"]))
            if not ARCHIVO.search(urlsplit(a["href"]).path):   # el enlace a la foto (galerías de WooCommerce) no es el producto
                if not a["alt"]:
                    self.nombres.add((limpia_url(a["href"]), txt))
                elif titulo and "".join(a["txt"]).split() == "".join(a["alt"]).split():
                    self.fotos.append((len(self.eventos), titulo))
                self.eventos.append(("a", a["href"], txt, a["p"], a["x"], a["ini"], a["r"]))
            self._a = None

    def _precio(self, v):
        self.eventos.append(("p", v))
        if self._a is not None:
            self._a["p"].append(v)

    def handle_data(self, data):
        if self._skip or self._oculto:
            return
        if self._a is not None:
            self._a["txt"].append(data)
        d = " ".join(data.split())
        if not d:
            return
        suelto, self._suelto = self._suelto, None
        entero, self._entero = self._entero, None
        if not self._tachado:
            num = ERA.sub(" ", d)
            c = CENTIMOS.match(d)
            if entero and c and (self._es_cent or entero[1] or c.group(1)):        # «29» + «99 €»: 29,99 €, no 99 €
                num = f"{entero[0]},{c.group(2)}{d[c.end():]}"
            moneda = re.match(r"(?:€|eur(?:os?)?\b)", num, re.I)
            if suelto and moneda and not NO_ES_PRECIO_DESPUES.match(num, moneda.end()):
                self._precio(suelto)
            for v in precios_en(num):
                self._precio(v)
            if NUM_SUELTO.fullmatch(num):
                self._suelto = precio_texto(num)
            e = ENTERO_SUELTO.fullmatch(d)
            self._entero = e.groups() if e and num == d else None
        elif self._tachado == self._regular:      # «regular-price»: en unas tiendas el de antes, en otras el único que hay
            for v in precios_en(d):
                self.eventos.append(("r", v))
                if self._a is not None:
                    self._a["r"].append(v)
        if self._a is not None:
            self._a["x"].append(d)
        self.eventos.append(("x", d))


# Sugerencias del buscador de la tienda («En lugar de lo anterior, busca X» en Amazon): llevan a otra búsqueda, no a un producto.
SUGERENCIA = re.compile(r"^\s*(en lugar de lo anterior|buscar en su lugar|busca en su lugar|quiz[aá]s? quisiste decir|quisiste decir|"
                        r"mostrando resultados (de|para)|resultados para|search instead|did you mean|showing results for)", re.I)


def es_otra_busqueda(url, base):
    """¿El enlace lleva a la propia página de resultados (misma ruta y los mismos parámetros de búsqueda) y no a un producto?"""
    u, b = urlparse(url), urlparse(base)
    claves_b = {k for k, _ in parse_qsl(b.query)}
    return bool(claves_b) and u.netloc == b.netloc and u.path == b.path and claves_b <= {k for k, _ in parse_qsl(u.query)}


def _es_portada(url):
    """El logo de la tienda: el texto de detrás y el tope del filtro de precios salían como un producto (Mazvigo: «marvel champions», 300 €)."""
    u = urlparse(url)
    return u.path in ("", "/") and not u.query and not u.fragment        # la ferretería y Dynos llevan el producto en el «#…»


def _forma(url):
    """Forma de la dirección de una ficha: dominio, número de tramos de la ruta y extensión («/juego-123.html»)."""
    u = urlparse(limpia_url(url))
    tramos = [t for t in u.path.split("/") if t]
    return u.netloc, len(tramos), tramos[-1].rpartition(".")[2] if tramos and "." in tramos[-1] else ""


_CANONICA = re.compile(r"""<link[^>]+rel=["']canonical["'][^>]*>""", re.I)
_BUSQUEDA_URL = re.compile(r"[?&](?:s|q|k|search|search_query|query|keywords?|busqueda|buscar)=|/(?:search|buscar|busqueda)\b", re.I)


def _ficha_unica(html, base, palabras):
    """Si la página es la ficha de un producto (WooCommerce y otras saltan a ella cuando la búsqueda da un solo
    resultado), ese producto con su precio y su dirección de verdad. Antes se tomaba el enlace de su foto y un precio
    de otra parte de la página (MarketPvp: 19,75 € en vez de 35,95 €)."""
    m = _CANONICA.search(html)
    canonica = re.search(r"""\shref=(["'])(.*?)\1""", m.group(0)) if m else None      # el href de verdad (no data-href) y con su comilla
    canonica = une(base, _html.unescape(canonica.group(2))) if canonica else ""
    if (not canonica or urlparse(canonica).scheme not in ("http", "https") or _BUSQUEDA_URL.search(canonica)
            or urlparse(canonica).path in ("", "/")):
        return None
    # Varios productos en la página (relacionados en JSON-LD): solo vale el de la ficha (su url es la canónica) o el único
    productos = []
    for bloque in _LD.findall(html):
        try:
            productos += [n for n in _nodos(json.loads(bloque.strip())) if "Product" in (n.get("@type") if isinstance(n.get("@type"), list) else [n.get("@type")]) and "offers" in n]
        except ValueError:
            continue
    propios = [n for n in productos if isinstance(n.get("url"), str) and n["url"] and urlparse(une(base, n["url"])).path.rstrip("/") == urlparse(canonica).path.rstrip("/")]
    if len(productos) > 1 and not propios:
        return None
    es_ficha = bool(propios) or re.search(r"""og:type["']\s+content=["'](?:og:)?product""", html, re.I) or "single-product" in html
    if not es_ficha:              # p. ej. una categoría con el precio de su primera tarjeta en los metadatos
        return None
    d = datos_producto(html, canonica) if len(productos) <= 1 else datos_producto('<script type="application/ld+json">' + json.dumps(propios[0]) + "</script>", canonica)
    if not d or not d.get("titulo"):
        return None
    d["titulo"] = " ".join(_html.unescape(_html.unescape(d["titulo"])).split())     # WooCommerce lo escapa (a veces dos veces): «&amp;amp;»
    if not all(encaja(normaliza(d["titulo"]), w) for w in palabras):
        return None
    # como en un listado: el nombre también dice si es una preventa o está agotado («PREVENTA Civil War»)
    return {"titulo": d["titulo"], "url": limpia_url(canonica), "precio": d["precio"],
            "agotado": bool(d.get("agotado")) or bool(AGOTADO.search(d["titulo"])),
            "preventa": bool(d.get("preventa")) or bool(PREVENTA.search(d["titulo"])), "estado": ""}


def _nombre_de_la_foto(p):
    """La tienda copia una ficha y deja en la foto el nombre de la otra (Santuario: «Agentes de SHIELD» con el de «Los más buscados»).
    Si el título del enlace de la foto es el nombre que se lee en otro enlace a la misma ficha, ese es el bueno."""
    for i, titulo in p.fotos:
        e = p.eventos[i]
        if titulo != e[2] and (limpia_url(e[1]), titulo) in p.nombres:
            p.eventos[i] = (e[0], e[1], titulo, *e[3:])


def _nombra_vacios(ev, palabras):
    """Tarjetas cuyo enlace no lleva texto: el nombre y el precio van sueltos justo detrás, antes de otro enlace (Genexcomics). Ese
    nombre pasa a ser el del enlace, si ningún otro enlace a la misma ficha lleva el suyo."""
    con_texto = {limpia_url(e[1]) for e in ev if e[0] == "a" and len(e[2]) >= 4}
    fin = len(ev)                             # dónde empieza el enlace siguiente
    for i in range(len(ev) - 1, -1, -1):
        e = ev[i]
        if e[0] != "a":
            continue
        if not e[2] and limpia_url(e[1]) not in con_texto:
            nombre = ""
            for f in ev[i + 1:fin]:
                if f[0] == "p":
                    if nombre:
                        ev[i] = (e[0], e[1], nombre, *e[3:])
                    break
                if f[0] == "x" and not nombre and len(f[1]) >= 4 and all(encaja(normaliza(f[1]), w) for w in palabras):
                    nombre = f[1]
        fin = e[5]


def sugerencias_shopify(html, base, consulta):
    """La lista de productos con precio y stock que da toda tienda Shopify, si esta página es su buscador, encuentra lo que buscas y
    no pone precios (The Curiosity Shop). None si no es el caso."""
    if "/cdn/shop/" not in html or not urlparse(base).path.rstrip("/").endswith("/search"):
        return None
    palabras, p = normaliza(consulta).split(), _Parser(base)
    p.feed(html)
    if not any(e[0] == "a" and "/products/" in e[1] and all(encaja(normaliza(e[2]), w) for w in palabras) for e in p.eventos):
        return None
    u = urlparse(base)
    return f"{u.scheme}://{u.netloc}{SHOPIFY}?q={{q}}&resources%5Btype%5D=product&resources%5Blimit%5D={SHOPIFY_MAX}"


SHOPIFY, SHOPIFY_MAX = "/search/suggest.json", 10      # no da más de 10


def shopify_llena(texto, base):
    """¿Es esa lista y trae todos los que caben? Puede haber más productos que no se ven."""
    return urlparse(base).path == SHOPIFY and texto.count('"available"') >= SHOPIFY_MAX


def _de_shopify(texto, base, palabras):
    """Los productos de esa lista que encajan con la búsqueda. Leída con Chrome viene dentro de una página."""
    if texto.lstrip().startswith("<"):
        texto = _html.unescape(re.sub(r"<[^>]+>", "", texto))
    try:
        ps = json.loads(texto)["resources"]["results"]["products"]
    except (ValueError, KeyError, TypeError):
        return []
    out = []
    for x in ps:
        titulo, precio = " ".join(str(x.get("title") or "").split()), a_numero(x.get("price") or "")
        if titulo and precio and x.get("url") and all(encaja(normaliza(titulo), w) for w in palabras):
            out.append({"titulo": titulo, "url": une(base, x["url"].split("?")[0]), "precio": precio, "agotado": x.get("available") is False,
                        "preventa": bool(PREVENTA.search(titulo)), "estado": ""})
    return out


def _bien_escrito(nombre, otros):
    """El nombre sacado de la dirección («El senor de los anillos destino de la comunidad») tal como lo escribe otro enlace a la misma
    ficha, el de la foto («El Señor de los Anillos Destino de La Comunidad | Juegos de Mesa | Gameria»), si empieza diciendo lo mismo."""
    buscado = normaliza(nombre).split()
    for t in otros:
        w = t.split()
        for n in range(1, len(w) + 1):
            dicho = normaliza(" ".join(w[:n])).split()
            if len(dicho) >= len(buscado):
                if dicho == buscado:
                    return " ".join(w[:n]).rstrip(" |:,;·–-")
                break
    return nombre


def _sin_tienda(titulo, base):
    """Sin el nombre de la tienda detrás: «… | La Cueva Roja», «… | Atheneas»."""
    nombre, _, final = titulo.rpartition("|")
    final = normaliza(final).replace(" ", "")
    return nombre.strip() if len(nombre.strip()) >= 4 and len(final) >= 4 and final in re.sub("[^a-z0-9]", "", urlparse(base).netloc.lower()) else titulo


def _tras_su_foto(ev, i, url, formas, iguales, ventana):
    """Los textos del enlace anterior a esta misma ficha y los que hay hasta el del nombre (el ev[i])."""
    for j in range(i - 1, max(-1, i - 1 - ventana), -1):
        f = ev[j]
        if f[0] == "fin":
            break
        if f[0] == "a":
            if limpia_url(f[1]) == url:
                return list(f[4]) + [x[1] for x in ev[j + 1:ev[i][5]] if x[0] == "x"]
            if _forma(f[1]) in formas and urlparse(limpia_url(f[1])).path not in iguales:      # otro producto
                break
    return []


def analiza(html, base, consulta, ventana=40, con_estado=False):
    """Devuelve (productos, url_de_la_página_siguiente|None).
    Producto: {titulo, url, precio, agotado, preventa, estado}."""
    palabras = normaliza(consulta).split()
    if urlparse(base).path == SHOPIFY:
        return _de_shopify(html, base, palabras), None
    unica = _ficha_unica(html, base, palabras)
    if unica:                     # la búsqueda encontró un solo producto y la tienda saltó directamente a su ficha
        return [unica], None
    p = _Parser(base)
    p.feed(html)
    _nombre_de_la_foto(p)
    ev = p.eventos
    _nombra_vacios(ev, palabras)
    encajan = [i for i, e in enumerate(ev) if e[0] == "a" and len(e[2]) >= 4 and all(encaja(normaliza(e[2]), w) for w in palabras)
               and not SUGERENCIA.match(e[2]) and not es_otra_busqueda(e[1], base) and not _es_portada(e[1])]
    # La tarjeta también acaba donde empieza la de otro producto que NO encaja (su enlace tiene la misma forma de ficha):
    # si no, su «En reposición» se le atribuía al anterior (Dungeon Marvels: Mage Knight salía agotado por el de Krang).
    formas = {_forma(ev[i][1]) for i in encajan}
    direcciones = [limpia_url(ev[i][1]) for i in encajan]
    ultimo = {u: k for k, u in enumerate(direcciones)}         # el último enlace de cada producto
    esta = urlparse(base).path                                 # «Vista rápida» (href="#") lleva a esta misma página: no es otro producto
    out, vistos, previos, regulares, nombres = [], set(), {}, {}, None
    for k, i in enumerate(encajan):
        e = ev[i]
        limite = ev[encajan[k + 1]][5] if k + 1 < len(encajan) else len(ev)   # el siguiente producto empieza ahí
        propia = urlparse(limpia_url(e[1])).path
        otro = next((j for j in range(i + 1, min(limite, i + 1 + ventana)) if ev[j][0] == "a" and _forma(ev[j][1]) in formas
                     and urlparse(limpia_url(ev[j][1])).path not in (propia, esta)), None)
        if otro is not None:
            limite = ev[otro][5]
        limite = next((j for j in range(i + 1, min(limite, i + 1 + ventana)) if ev[j][0] == "fin"), limite)     # el pie («Preventas») no es suyo
        titulo, textos, precio = e[2], list(e[4]), (e[3][0] if e[3] else None)
        regular = e[6][0] if e[6] else None
        pv = re.search(r"(\d+(?:[.,]\d{1,2})?)\s*€\s*,\s*\d+(?:[.,]\d{1,2})?\s*€\s*$", titulo) if "Estado:" in titulo else None
        if pv:                                   # Vinted: «..., Estado: Muy bueno, 1.00 €, 1.75 €» (artículo y con protección)
            precio = a_numero(pv.group(1))
        for j in range(i + 1, min(i + 1 + ventana, max(limite, i + 1))):
            f = ev[j]
            if f[0] == "p" and precio is None:
                precio = f[1]
            elif f[0] == "r":
                regular = regular or f[1]
            elif f[0] == "x":
                textos.append(f[1])
        url = direcciones[k]
        if precio is None:          # el «regular-price» solo vale si la tarjeta no da otro: se decide en su último enlace
            regulares[url] = regulares.get(url) or regular
            precio = regulares[url] if k == ultimo[url] else None
        if precio is None and url not in vistos:     # enlace de la imagen: lo que va hasta el del título («Agotado») es suyo
            previos.setdefault(url, []).extend(textos)
        if precio is None or url in vistos or not url.startswith(("http://", "https://")):   # nunca «javascript:» y similares
            continue
        if url not in previos:           # su foto no lleva lo que buscas (nombre recortado o vacío): lo que va hasta el nombre también es suyo
            previos[url] = _tras_su_foto(ev, i, url, formas, (propia, esta), ventana)
        textos = previos.pop(url, []) + textos
        vistos.add(url)
        if titulo.endswith(("...", "…")) and len(titulo_desde_url(e[1])) > len(titulo):
            titulo = titulo_desde_url(e[1])
        if titulo == titulo_desde_url(e[1]):
            if nombres is None:
                nombres = {}
                for f in ev:
                    if f[0] == "a":
                        nombres.setdefault(limpia_url(f[1]), []).append(f[2])
            titulo = _bien_escrito(titulo, nombres[url])
        titulo = _sin_tienda(titulo_de_tarjeta(titulo, palabras), base)
        detalle = re.search(r"Estado:\s*([^,]+)", titulo)         # Vinted: «Título, Marca: X, Estado: Muy bueno, 1.00 €»
        en_el_titulo = bool(AGOTADO_TITULO.search(titulo))
        titulo = limpia_titulo(re.split(r",\s*(?:Marca|Estado|Tama[ñn]o):", titulo)[0].strip())
        marca = re.match(r"\s*(producto agotado|agotado|sin stock|fuera de stock)\s*[:\-–]?\s*", titulo, re.I)
        if marca:                                    # Turol Games: «Producto agotado Marvel Champions…» dentro del título
            titulo = titulo[marca.end():]
        preventa = bool(PREVENTA.search(titulo) or any(PREVENTA.search(t) for t in textos))
        agotado = en_el_titulo or bool(marca) or any(AGOTADO.search(t) for t in textos) or (not preventa and any(RESERVA.fullmatch(t.strip()) for t in textos))
        estado = ""
        if con_estado and detalle:
            estado = detalle.group(1).strip().lower()
        elif con_estado:
            for t in textos:
                m = len(t) <= 45 and ESTADO.search(t)
                if m:
                    estado = m.group(1).lower()
                    break
        out.append({"titulo": titulo, "url": url, "precio": precio, "agotado": agotado, "preventa": preventa, "estado": estado})
    return out, p.elegir_siguiente() or _siguiente_sin_enlace(html, base)


def _siguiente_sin_enlace(html, base):
    m = QUEDAN.search(html)
    if not m:
        return None
    u = urlparse(base)
    q = [(k, v) for k, v in parse_qsl(u.query, keep_blank_values=True) if k != "page"]
    n = int(next((v for k, v in parse_qsl(u.query) if k == "page" and v.isdigit()), 1))
    visto, total, ultima, hay = m.groups()
    if hay or (ultima and int(ultima) > n) or (visto and int(visto) < int(total)):
        return urlunparse((u.scheme, u.netloc, u.path, u.params, urlencode(q + [("page", n + 1)]), ""))
    return None


def extrae(html, base, consulta, ventana=40, con_estado=False):
    return analiza(html, base, consulta, ventana, con_estado)[0]


# ---- páginas de un solo producto (búsqueda abierta) -------------------------------------------------

_LD = re.compile(r'<script[^>]+type=["\']application/ld\+json["\'][^>]*>(.*?)</script>', re.S | re.I)
_META = re.compile(r"<meta\s+[^>]*>", re.I)


def _nodos(obj):
    if isinstance(obj, list):
        for o in obj:
            yield from _nodos(o)
    elif isinstance(obj, dict):
        yield obj
        for v in obj.values():
            if isinstance(v, (dict, list)):
                yield from _nodos(v)


def _meta(html):
    d = {}
    for m in _META.finditer(html):
        tag = m.group(0)
        k = re.search(r'(?:property|name|itemprop)=["\']([^"\']+)', tag, re.I)
        v = re.search(r'content=["\']([^"\']*)', tag, re.I)
        if k and v:
            d.setdefault(k.group(1).lower(), v.group(1))
    return d


def datos_producto(html, url=""):
    """Lee un producto de una página individual: JSON-LD (schema.org), Open Graph o microdatos.
    Devuelve {titulo, precio, moneda, agotado, preventa, url} o None. agotado/preventa son None si la página no dice
    la disponibilidad (Zacatrus no la pone): «no se sabe», no «hay stock»."""
    for bloque in _LD.findall(html):
        try:
            datos = json.loads(bloque.strip())
        except ValueError:
            continue
        for n in _nodos(datos):
            tipo = n.get("@type")
            tipos = tipo if isinstance(tipo, list) else [tipo]
            if "Product" not in tipos or "offers" not in n:
                continue
            ofertas = []
            for o in _nodos(n["offers"]):
                precio = a_numero(o.get("price") if o.get("price") not in (None, "") else o.get("lowPrice", ""))
                if precio:
                    disp = str(o.get("availability", "")).lower()
                    ofertas.append({"titulo": str(n.get("name", "")).strip(), "precio": precio, "moneda": o.get("priceCurrency", "EUR"),
                                    "agotado": any(s in disp for s in ("outofstock", "soldout", "discontinued")) if disp else None,
                                    "preventa": any(s in disp for s in ("preorder", "presale")) if disp else None,
                                    "url": n["url"] if isinstance(n.get("url"), str) and n["url"] else url})
            if ofertas:          # con variantes, la primera; si está agotada y queda otra, la más barata que quede
                quedan = [o for o in ofertas if o["agotado"] is False]
                return min(quedan, key=lambda o: o["precio"]) if ofertas[0]["agotado"] and quedan else ofertas[0]
    m = _meta(html)
    for clave in ("product:price:amount", "og:price:amount", "price"):
        precio = a_numero(m.get(clave, "")) if m.get(clave) else None
        if precio:
            disp = (m.get("product:availability") or m.get("og:availability") or "").lower()
            return {"titulo": (m.get("og:title") or "").strip(), "precio": precio,
                    "moneda": m.get("product:price:currency") or m.get("og:price:currency") or "EUR",
                    "agotado": ("out of stock" in disp or "oos" in disp) if disp else None,
                    "preventa": ("preorder" in disp) if disp else None, "url": url}
    return None


# Lo que dice la ficha de un producto agotado cuando no lo pone en sus datos: el botón para que te avisen. No vale un mensaje
# de stock genérico (Zacatrus pone «este producto está fuera de stock en nuestro almacén» en todas, del envío 24 h) ni
# «Agotado» a secas, que puede ser de los relacionados de abajo.
SIN_STOCK_FICHA = re.compile(r"av[ií]s(?:ame|adme|enme|arme)\s+cuando\s+(?:est[eé]|vuelva\s+a\s+estar|haya)\s+(?:disponible|stock)|"
                             r"notif[ií]c(?:ame|adme|arme)\s+cuando|"
                             r"no est[aá] disponible (?:para la venta|en este momento|actualmente)|"
                             r"no hay suficientes productos en stock", re.I)     # el mensaje de PrestaShop (Play Planet)


def sin_stock_pagina(html):
    """True si el texto visible de la ficha dice que el producto no se puede comprar ahora; None si no lo dice."""
    p = _Parser("")
    p.feed(html)
    return True if SIN_STOCK_FICHA.search(" ".join(e[1] for e in p.eventos if e[0] == "x")) else None


# ---- idioma real de un producto (ficha) --------------------------------------------------------------

MARCAS_UNICODE = re.compile(r"[\u200e\u200f\u202a-\u202e]+")
LENGUAS = re.compile(r"\b(castellano|espanol|spanish|ingles|english|frances|french|francais|aleman|german|deutsch|italiano|italian|"
                     r"portugues|portuguese|polaco|polish|neerlandes|dutch|catalan|euskera|gallego|ruso|russian|chino|japones|"
                     r"multilingue|multi-?idioma|independiente del idioma)\b")
ETIQUETA_IDIOMA = re.compile(r"^(?:idiomas?|language|languages|langue|sprache)\b[\s:：-]*(.*)$", re.I)


def idioma_pagina(html):
    """Valor del campo «Idioma» de la ficha de un producto («Francés», «Español, Inglés»…) o None.
    Lee las filas de detalles de Amazon y de otras tiendas, tanto «Idioma: Francés» como etiqueta y valor en elementos separados."""
    p = _Parser("")
    p.feed(html)
    textos = [MARCAS_UNICODE.sub("", e[1]).strip() for e in p.eventos if e[0] == "x"]
    for i, t in enumerate(textos):
        m = ETIQUETA_IDIOMA.match(re.sub(r"\s+", " ", t))
        if not m:
            continue
        valor = m.group(1).strip(" :：")
        if not valor:                  # etiqueta y valor separados: lo siguiente solo vale si es un idioma
            siguiente = next((x.strip(" :：") for x in textos[i + 1:i + 3] if x.strip(" :：")), "")
            valor = siguiente if LENGUAS.search(normaliza(siguiente)) else ""
        if valor and len(valor) <= 60:     # si no, sigue: Dungeon Marvels tiene un «Idiomas:» vacío antes del bueno
            return valor
    return None


PAIS_RESENA = re.compile(r"Rese[ñn]ado en ([A-ZÁÉÍÓÚ][\wáéíóúñ ]+?) el \d")


def idioma_por_resenas(html):
    """Amazon a veces vende aquí la edición de otro país sin decir el idioma (y con «Versión ES» en el título): sus
    opiniones son de allí. 'otro' si hay al menos 2 y ninguna de España; None si no se puede saber.
    Civil War (FFGMC56): 4 de Francia → francesa. Las ediciones en castellano probadas tienen opiniones de España."""
    paises = PAIS_RESENA.findall(html)
    return "otro" if len(paises) >= 2 and "España" not in paises else None


def codigo_idioma(valor):
    """'es' | 'en' | 'otro' a partir del texto de la ficha; None si está vacío. Si admite varios idiomas, manda el castellano."""
    n = normaliza(valor or "")
    if not n.strip():
        return None
    if re.search(r"\b(castellano|espanol|spanish)\b", n):
        return "es"
    if re.search(r"\b(ingles|english)\b", n):
        return "en"
    return "otro"


# ---- gastos de envío --------------------------------------------------------------------------------

_GRATIS = re.compile(r"(?:env[ií]os?|portes|gastos de env[ií]o):?(?:\s+[\w\-]+){0,3}?\s+(?:gratis|gratu[ií]t[oa]s?)[^.\d€]{0,45}?"
                     r"(?:a partir de|desde|superior(?:es)? a|m[aá]s de|por compras? de|en pedidos? (?:de|superiores a)):?\s*(\d+(?:[.,]\d{1,2})?)\s*(?:€|eur)", re.I)
_GRATIS2 = re.compile(r"(?:a partir de|desde|superior(?:es)? a|m[aá]s de)\s*(\d+(?:[.,]\d{1,2})?)\s*(?:€|eur)[^.\d€]{0,25}?(?:env[ií]o|portes)\s+gratis", re.I)
_COSTE = re.compile(r"(?:gastos de env[ií]o|env[ií]o est[aá]ndar|portes)[^.\d€]{0,30}?(\d+(?:[.,]\d{1,2})?)\s*(?:€|eur)", re.I)


def detecta_envio(html):
    """Busca en una página (la portada) el envío gratis desde X € y/o el coste del envío.
    Devuelve {'gratis_desde': float|None, 'coste': float|None}; es solo una pista y hay que revisarla."""
    p = _Parser("")
    p.feed(html)
    texto = " ".join(e[1] for e in p.eventos if e[0] == "x")
    g = _GRATIS.search(texto) or _GRATIS2.search(texto)
    c = next((m for m in _COSTE.finditer(texto) if not re.search(r"gratis|gratuit|partir|superior|m[aá]s de|desde", m.group(0), re.I)), None)
    coste = a_numero(c.group(1)) if c else None
    return {"gratis_desde": a_numero(g.group(1)) if g else None, "coste": coste if coste and 0 < coste < 40 else None}
