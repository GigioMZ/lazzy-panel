"""Stock de productos que se compran hechos (pastelería, sándwiches). Parte de un conteo (el stock de FUDO),
suma lo que llega por facturas vinculadas y resta lo vendido. Al subir un conteo nuevo, la diferencia con lo
esperado es merma (o entradas sin factura), y el stock vuelve a partir del conteo."""
from datetime import date, datetime, timedelta

import openpyxl

from . import finance as F


def es_stock(ruta):
    try:
        ws = openpyxl.load_workbook(ruta, read_only=True)
        if "Productos" not in ws.sheetnames:
            return False
        cab = next(ws["Productos"].iter_rows(values_only=True), ())
        return "Nombre" in cab and "Stock" in cab
    except Exception:
        return False


def leer(ruta):
    ws = openpyxl.load_workbook(ruta, read_only=True)["Productos"]
    filas = list(ws.iter_rows(values_only=True))
    cab = list(filas[0])
    i_n, i_s = cab.index("Nombre"), cab.index("Stock")
    i_m = cab.index("Stock Mínimo") if "Stock Mínimo" in cab else None
    out = []
    for r in filas[1:]:
        if r[i_n] and isinstance(r[i_s], (int, float)):
            out.append({"producto": str(r[i_n]).strip(), "cantidad": float(r[i_s]),
                        "minimo": float(r[i_m]) if i_m is not None and isinstance(r[i_m], (int, float)) else None})
    return out


def corte_ahora(ahora=None):
    """Hasta qué día de ventas refleja un conteo subido ahora: de tarde, incluye el día; de mañana, hasta ayer."""
    ahora = ahora or datetime.now()
    return (ahora.date() if ahora.hour >= 15 else ahora.date() - timedelta(days=1)).isoformat()


def guardar(con, filas, fecha=None, corte=None):
    fecha = fecha or date.today().isoformat()
    corte = corte or corte_ahora()
    ahora = datetime.now().isoformat(timespec="microseconds")
    con.execute("DELETE FROM stock_conteo WHERE fecha=?", (fecha,))
    try:
        from .alias import mapa
        alias = mapa(con)
    except Exception:
        alias = {}
    juntos = {}
    for f in filas:
        p = alias.get(f["producto"], f["producto"])
        q, mn = juntos.get(p, (0, None))
        juntos[p] = (q + f["cantidad"], f.get("minimo") if mn is None else mn)
    con.executemany("INSERT INTO stock_conteo(fecha,producto,cantidad,minimo,corte,creado,origen) VALUES (?,?,?,?,?,?,'archivo')",
                    [(fecha, p, q, mn, corte, ahora) for p, (q, mn) in juntos.items()])
    con.commit()
    return {"productos": len(filas), "fecha": fecha, "corte": corte}


def _movimientos(con, productos):
    """Entradas (facturas vinculadas y llegadas anotadas, también merma anotada con signo menos) y salidas (ventas, también
    dentro de combos) por producto. Cada movimiento es (fecha, cantidad, creado): «creado» permite ordenar contra un
    conteo del mismo día lo que se anotó después de subirlo."""
    ent, sal = {}, {}
    for r in con.execute("SELECT producto p, fecha f, cantidad q, creado c FROM stock_entrada"):
        ent.setdefault(r["p"], []).append((r["f"], r["q"], r["c"]))
    # facturas: cuentan el día en que llegaron al bot (≈ el día en que llegó la mercadería), no la fecha impresa
    llegada = lambda f, c: max(f, c[:10]) if c else f
    for r in con.execute("SELECT v.destino p, c.fecha_doc f, c.creado c, SUM(l.cantidad * v.divisor) q FROM vinculo v "
                         "JOIN factura_linea l ON l.rut=v.rut AND l.descripcion=v.clave "
                         "JOIN compra c ON c.tipo_doc=l.tipo_doc AND c.rut=l.rut AND c.folio=l.folio "
                         "WHERE v.tipo='producto' AND l.tipo_doc<>61 AND NOT EXISTS "
                         "(SELECT 1 FROM factura_reparto r WHERE r.tipo_doc=l.tipo_doc AND r.rut=l.rut AND r.folio=l.folio AND r.clave=l.descripcion) "
                         "GROUP BY 1, 2, 3"):   # una línea mixta sin reparto queda entera en su producto principal (se compensa por proveedor)
        ent.setdefault(r["p"], []).append((llegada(r["f"], r["c"]), r["q"] or 0, r["c"]))
    for r in con.execute("SELECT r.producto p, c.fecha_doc f, c.creado c, SUM(r.cantidad) q FROM factura_reparto r "
                         "JOIN compra c ON c.tipo_doc=r.tipo_doc AND c.rut=r.rut AND c.folio=r.folio GROUP BY 1, 2, 3"):
        ent.setdefault(r["p"], []).append((llegada(r["f"], r["c"]), r["q"] or 0, r["c"]))
    nombres = [r[0] for r in con.execute("SELECT DISTINCT producto FROM venta_producto")]
    partes = {n: [x for x in F.componentes(n, nombres) if x] for n in nombres if "+" in n}
    api = salidas_api(con)          # días con ventas de la API: venta por venta, con lo que se eligió dentro de cada combo
    dias_api = {f for f, _, _ in api}
    for r in con.execute("SELECT producto p, fecha f, SUM(cantidad) q FROM venta_producto GROUP BY 1, 2"):
        if r["f"] in dias_api:
            continue
        for prod in ([r["p"]] if r["p"] not in partes else partes[r["p"]]):
            if prod in productos:
                sal.setdefault(prod, []).append((r["f"], r["q"], "venta"))
    for f, p, q in api:
        for prod in ([p] if "+" not in p else [x for x in F.componentes(p, nombres + [p]) if x]):
            if prod in productos:
                sal.setdefault(prod, []).append((f, q, "venta"))
    return ent, sal


def salidas_api(con):
    """Lo que salió de cada producto según la API: [(fecha, producto, cantidad)]. Un combo que trae dentro lo que se
    eligió («Cappu + Sandwich» con su Ciabatta Salame Queso) descuenta eso; si no trae nada, se parte por el nombre."""
    try:
        filas = con.execute("SELECT v.fecha f, i.id, i.producto p, i.cantidad q, i.padre_id padre FROM fudo_item i JOIN fudo_venta v "
                            "ON v.id=i.venta_id WHERE v.estado='CLOSED' AND i.cancelado=0 AND i.producto IS NOT NULL").fetchall()
    except Exception:          # base sin las tablas de la API
        return []
    try:
        from .alias import mapa
        alias = mapa(con)
    except Exception:
        alias = {}
    con_hijos = {r["padre"] for r in filas if r["padre"] is not None}
    out = {}
    for r in filas:
        nombre = alias.get(r["p"], r["p"])
        if r["padre"] is None and r["id"] in con_hijos and "+" in nombre:
            continue                   # el combo se descuenta por lo que trae dentro
        k = (r["f"], nombre)
        out[k] = out.get(k, 0) + (r["q"] or 0)
    return [(f, p, q) for (f, p), q in out.items()]


def _despues(mov, conteo):
    """¿El movimiento es posterior al conteo?
    Ventas: las de días posteriores al corte (hasta dónde reflejaba ventas el stock contado).
    Entradas (facturas, llegadas, merma): las de días posteriores al día del conteo; las del mismo día, solo si se
    anotaron después de contar (lo que llegó antes ya estaba en el conteo)."""
    f, _, creado = mov
    if conteo is None:
        return True
    if creado == "venta":
        return f > conteo["corte"]
    dia = conteo.get("fecha") or conteo["corte"]
    if f != dia:
        return f > dia
    return bool(creado and conteo.get("creado") and creado >= conteo["creado"])


def _suma(movs, a, b=None):
    """Movimientos posteriores al conteo a y no posteriores al conteo b (b puede ser una fecha AAAA-MM-DD)."""
    if isinstance(b, str):
        b = {"corte": b, "creado": "9999"}
    return sum(m[1] for m in movs if _despues(m, a) and (b is None or not _despues(m, b)))


def _conteos(con):
    """Conteos por producto. El último archivo de stock de FUDO manda: es 100% real, así que lo de antes en el mismo día
    se reemplaza (guardar) y los productos que ya no vienen en él salen del stock."""
    vigentes = {r[0] for r in con.execute("SELECT producto FROM stock_conteo WHERE origen='archivo' AND fecha = "
                                          "(SELECT MAX(fecha) FROM stock_conteo WHERE origen='archivo')")}
    por = {}
    for r in con.execute("SELECT * FROM stock_conteo ORDER BY fecha, creado"):
        if not vigentes or r["producto"] in vigentes:
            por.setdefault(r["producto"], []).append(dict(r))
    return por


def estado(con, cfg, hoy=None):
    """Stock esperado hoy de cada producto contado, con su valor al costo."""
    hoy = (hoy or date.today()).isoformat()
    por = _conteos(con)
    ent, sal = _movimientos(con, set(por))
    costos = cfg["costo_producto"]
    recientes = vendidos_recientes(con)
    out = []
    for p, cs in por.items():
        u = cs[-1]
        e, s = _suma(ent.get(p, []), u, hoy), _suma(sal.get(p, []), u, hoy)
        esperado = u["cantidad"] + e - s
        c = (costos.get(p) or {}).get("costo")
        activo = esperado > 0 or p in recientes     # en 0 y sin ventas en 4 semanas: ya no se vende
        out.append({"producto": p, "conteo": u["cantidad"], "fecha": u["fecha"], "entradas": e, "ventas": s, "esperado": esperado,
                    "minimo": u["minimo"], "bajo": activo and u["minimo"] is not None and esperado <= u["minimo"], "costo": c, "activo": activo,
                    "valor": round(max(esperado, 0) * c) if c is not None else None})
    return sorted(out, key=lambda x: x["producto"])


def vendidos_recientes(con, dias=28):
    """Productos (también dentro de combos) vendidos en las últimas `dias` con ventas cargadas."""
    ult = con.execute("SELECT MAX(fecha) FROM venta_producto").fetchone()[0]
    if not ult:
        return set()
    desde = (date.fromisoformat(ult) - timedelta(days=dias - 1)).isoformat()
    nombres = [r[0] for r in con.execute("SELECT DISTINCT producto FROM venta_producto WHERE fecha >= ? AND cantidad > 0", (desde,))]
    todos = [r[0] for r in con.execute("SELECT DISTINCT producto FROM venta_producto")]
    out = set(nombres)
    for n in nombres:
        if "+" in n:
            out |= {x for x in F.componentes(n, todos) if x}
    return out


def ajustes(con, cfg):
    """Cada vez que se subió un conteo: lo esperado contra lo contado, producto por producto."""
    por = _conteos(con)
    ent, sal = _movimientos(con, set(por))
    costos = cfg["costo_producto"]
    hasta = ventas_hasta(con)
    out = []
    for p, cs in por.items():
        for a, b in zip(cs, cs[1:]):
            e, s = _suma(ent.get(p, []), a, b), _suma(sal.get(p, []), a, b)
            esperado = a["cantidad"] + e - s
            dif = b["cantidad"] - esperado
            c = (costos.get(p) or {}).get("costo")
            out.append({"producto": p, "fecha": b["fecha"], "desde": a["fecha"], "antes": a["cantidad"], "entradas": e, "ventas": s,
                        "esperado": esperado, "contado": b["cantidad"], "dif": dif, "costo": c,
                        "valor": round(dif * c) if c is not None else None,
                        "pendiente": _faltan_dias(hasta, b["corte"])})
    return sorted(out, key=lambda x: (x["fecha"], x["producto"]), reverse=True)


def _faltan_dias(hasta, corte):
    """¿Hay días abiertos (lunes a sábado) después de la última venta cargada y hasta el corte del conteo?"""
    if not hasta:
        return True
    d, fin = date.fromisoformat(hasta) + timedelta(days=1), date.fromisoformat(corte)
    while d <= fin:
        if d.weekday() != 6:
            return True
        d += timedelta(days=1)
    return False


def ventas_hasta(con):
    """Último día con ventas de FUDO cargadas."""
    return con.execute("SELECT MAX(fecha) FROM venta_producto").fetchone()[0]


def falta_ventas(con):
    """Si el último stock subido refleja ventas que todavía no están cargadas, el día hasta el que faltan (si no, None).
    Mientras falten, esa comparación no cuenta como merma: el panel no sabe qué se vendió."""
    r = con.execute("SELECT MAX(corte) FROM stock_conteo WHERE origen='archivo'").fetchone()[0]
    h = ventas_hasta(con)
    return r if r and _faltan_dias(h, r) else None


def merma_mes(con, periodo, cfg):
    """Valor de lo que faltó en los conteos de un mes.
    Faltantes y sobrantes se compensan dentro de cada proveedor: una factura que junta productos («tartas veg/sg»,
    «barras veganas») se vincula a uno solo, así que a uno le sobra lo que al otro le falta. Y un sobrante en un conteo
    posterior recupera lo que ese proveedor tenía de faltante (llegó con fecha distinta a la factura): esa recuperación
    resta merma en el mes en que se detecta. Un sobrante sin faltante previo no es ganancia."""
    if not con.execute("SELECT 1 FROM stock_conteo WHERE fecha LIKE ? LIMIT 1", (periodo + "%",)).fetchone():
        return 0
    grupo = {r["destino"]: r["rut"] for r in con.execute("SELECT destino, rut FROM vinculo WHERE tipo='producto'")}
    for r in con.execute("SELECT rut, productos FROM vinculo_mixto"):
        for p in r["productos"].split("|"):
            grupo.setdefault(p, r["rut"])
    por_fecha = {}
    for a in ajustes(con, cfg):
        if a["valor"] is not None and not a["pendiente"]:
            g = por_fecha.setdefault(a["fecha"], {})
            k = grupo.get(a["producto"], a["producto"])
            g[k] = g.get(k, 0) + a["valor"]
    deficit, total = {}, 0
    for f in sorted(por_fecha):
        for k, v in por_fecha[f].items():
            m = -v if v < 0 else -min(v, deficit.get(k, 0))
            deficit[k] = deficit.get(k, 0) + m
            if f[:7] == periodo:
                total += m
    return total


def valor(con, cfg, fecha):
    """Valor al costo del stock al cierre de un día. None si todavía no había ningún conteo."""
    por = _conteos(con)
    ent, sal = _movimientos(con, set(por))
    costos = cfg["costo_producto"]
    total, hay = 0, False
    for p, cs in por.items():
        prev = [c for c in cs if c["corte"] <= fecha]
        if not prev:
            continue
        hay = True
        u = prev[-1]
        q = u["cantidad"] + _suma(ent.get(p, []), u, fecha) - _suma(sal.get(p, []), u, fecha)
        total += max(q, 0) * ((costos.get(p) or {}).get("costo") or 0)
    return round(total) if hay else None


def productos(con):
    return [r[0] for r in con.execute("SELECT DISTINCT producto FROM stock_conteo ORDER BY 1")]


def _singular(pal, vocab):
    """«galletas rellenas» → «galleta rellena», «limones» → «limon» (solo si la forma singular existe en algún producto)."""
    out = []
    for w in pal:
        if w not in vocab and w.endswith("es") and w[:-2] in vocab:
            w = w[:-2]
        elif w not in vocab and w.endswith("s") and w[:-1] in vocab:
            w = w[:-1]
        out.append(w)
    return out


def _corregir(pal, vocab):
    """Errores de tipeo por palabra («vengasito» → «vegansito»), solo si hay una palabra muy parecida."""
    import difflib
    out = []
    for w in pal:
        if w not in vocab and len(w) >= 4:
            c = difflib.get_close_matches(w, vocab, n=1, cutoff=0.8)
            w = c[0] if c else w
        out.append(w)
    return out


def buscar(con, texto):
    """Producto del stock al que se refiere un texto («ciabatta jamon» → Ciabatta Jamon queso). Acepta plurales
    («galletas rellenas») y errores de tipeo chicos («vengasito»)."""
    ps = {F._norm(p): p for p in productos(con)}
    vocab = {w for k in ps for w in k.split()}
    t = " ".join(_corregir(_singular(F._norm(texto).split(), vocab), vocab))
    if t in ps:
        return ps[t]
    pal = set(t.split())
    cands = [(len(pal & set(k.split())) / max(len(pal), 1), -len(k), p) for k, p in ps.items() if pal & set(k.split())]
    cands = [c for c in cands if c[0] >= 0.99] or [c for c in cands if c[0] >= 0.6]
    if not cands or len([k for k in ps if pal <= set(k.split())]) > 1:
        return None     # «cheesecake» puede ser berries, prestigio o choconaranja: mejor preguntar que adivinar
    return max(cands)[2]


def sugerir_producto(con, texto):
    """Si un nombre no se reconoce, el producto más parecido (para preguntar «¿quisiste decir…?»), o None."""
    import difflib
    ps = {F._norm(p): p for p in productos(con)}
    c = difflib.get_close_matches(F._norm(texto), list(ps), n=1, cutoff=0.6)
    return ps[c[0]] if c else None


def parecidos(con, texto):
    """Productos que calzan con un nombre ambiguo («cheesecake» → los tres cheesecakes)."""
    ps = {F._norm(p): p for p in productos(con)}
    vocab = {w for k in ps for w in k.split()}
    pal = set(_corregir(_singular(F._norm(texto).split(), vocab), vocab))
    return [p for p in productos(con) if pal and pal <= set(F._norm(p).split())]


def registrar_llegada(con, producto, cantidad, fecha=None, nota=None, origen="panel"):
    """Llegada (cantidad positiva) o merma anotada (negativa, origen que empieza con «merma»). Devuelve el id."""
    cur = con.execute("INSERT INTO stock_entrada(fecha,producto,cantidad,nota,origen,creado) VALUES (?,?,?,?,?,?)",
                      (fecha or date.today().isoformat(), producto, float(cantidad), nota, origen, datetime.now().isoformat(timespec="microseconds")))
    con.commit()
    return cur.lastrowid


def ajustar(con, producto, cantidad, fecha=None, corte=None):
    """Conteo de un solo producto («quedan 12 brownies»). Devuelve lo que esperaba el panel antes del ajuste."""
    from . import finance as F
    esp = next((x["esperado"] for x in estado(con, F.load_cfg(con)) if x["producto"] == producto), None)
    fecha = fecha or date.today().isoformat()
    minimo = con.execute("SELECT minimo FROM stock_conteo WHERE producto=? ORDER BY fecha DESC LIMIT 1", (producto,)).fetchone()
    # si ese día se subió el archivo, el ajuste lo reemplaza pero el producto sigue siendo parte de ese archivo
    previo = con.execute("SELECT origen FROM stock_conteo WHERE fecha=? AND producto=?", (fecha, producto)).fetchone()
    con.execute("DELETE FROM stock_conteo WHERE fecha=? AND producto=?", (fecha, producto))
    con.execute("INSERT INTO stock_conteo(fecha,producto,cantidad,minimo,corte,creado,origen) VALUES (?,?,?,?,?,?,?)",
                (fecha, producto, float(cantidad), minimo[0] if minimo else None, corte or corte_ahora(),
                 datetime.now().isoformat(timespec="microseconds"), previo[0] if previo and previo[0] == "archivo" else "ajuste"))
    con.commit()
    return esp


def merma_anotada(con, periodo, cfg):
    """Valor de lo anotado como merma (se botó, se regaló) en el mes."""
    costos = cfg["costo_producto"]
    return round(sum(-r["cantidad"] * ((costos.get(r["producto"]) or {}).get("costo") or 0) for r in con.execute(
        "SELECT producto, cantidad FROM stock_entrada WHERE fecha LIKE ? AND origen LIKE 'merma%'", (periodo + "%",))))


def bajo_minimo(con, cfg, hoy=None):
    return [x for x in estado(con, cfg, hoy) if x["bajo"]]


def de_factura(con, rut, folio, cfg, hoy=None):
    """Productos del stock que llegaron en una factura, con lo que debería quedar ahora."""
    llegados = {r["destino"]: r["q"] for r in con.execute(
        "SELECT v.destino, SUM(l.cantidad * v.divisor) q FROM factura_linea l JOIN vinculo v ON v.rut=l.rut AND v.clave=l.descripcion "
        "WHERE l.rut=? AND l.folio=? AND v.tipo='producto' AND NOT EXISTS "
        "(SELECT 1 FROM factura_reparto r WHERE r.tipo_doc=l.tipo_doc AND r.rut=l.rut AND r.folio=l.folio AND r.clave=l.descripcion) "
        "GROUP BY v.destino", (rut, folio))}
    for r in con.execute("SELECT producto, SUM(cantidad) q FROM factura_reparto WHERE rut=? AND folio=? GROUP BY 1", (rut, folio)):
        llegados[r["producto"]] = llegados.get(r["producto"], 0) + r["q"]
    est = {x["producto"]: x for x in estado(con, cfg, hoy)}
    return [(p, q, est[p]["esperado"]) for p, q in llegados.items() if p in est]


_LLEGADA = r"^\s*(?:llegaron|lleg[oó]|entraron|recibimos|trajimos|ingresaron)\s+(.+)$"
_AJUSTE = r"^\s*(?:quedan|queda|hay|tenemos|stock(?: de)?)\s+(.+)$"
_MERMA = r"^\s*(?:merma|se botaron|se bot[oó]|botamos|se venci[oó]|se vencieron|se cay[oó]|se cayeron|regalamos|se regal[oó])\s+(?:de\s+)?(.+)$"


def _items(con, texto):
    import re
    out, faltan, sugerencias = [], [], []
    texto, _, motivo = texto.partition(" por ")
    for parte in re.split(r",|;|\sy\s|\n", texto):
        m2 = re.match(r"\s*(\d+(?:[.,]\d+)?)\s+(?:de\s+)?(.+?)\s*$", parte) or re.match(r"\s*(.+?)\s+(\d+(?:[.,]\d+)?)\s*$", parte)
        if not m2:
            continue
        n, nombre = (m2.group(1), m2.group(2)) if m2.group(1)[0].isdigit() else (m2.group(2), m2.group(1))
        p = buscar(con, nombre)
        if p:
            out.append((p, float(n.replace(",", "."))))
        else:
            ops = parecidos(con, nombre)
            faltan.append(nombre.strip() + (f" (¿{', '.join(ops[:-1])} o {ops[-1]}?)" if len(ops) > 1 else ""))
            sg = None if len(ops) > 1 else sugerir_producto(con, nombre)
            if sg:
                sugerencias.append((nombre.strip(), sg, float(n.replace(",", "."))))
    return {"items": out, "faltan": faltan, "sugerencias": sugerencias, "motivo": motivo.strip()[:80] or None}


def parsear_stock(con, texto):
    """Mensajes de stock: llegada, ajuste o merma. None si el texto no es de stock."""
    import re
    for tipo, rx in (("llegada", _LLEGADA), ("ajuste", _AJUSTE), ("merma", _MERMA)):
        m = re.match(rx, texto.strip(), re.I)
        if m:
            r = _items(con, m.group(1))
            if tipo != "llegada" and not r["items"] and not r["faltan"]:
                return None
            if tipo == "merma" and not r["motivo"]:      # el verbo ya dice el motivo
                v = texto.strip().lower()
                r["motivo"] = "regalo" if "regal" in v else "se cayó" if "cay" in v else "vencido" if "venci" in v else None
            return dict(r, tipo=tipo)
    return None


def parsear_llegada(con, texto):
    """«llegaron 10 ciabatta jamon queso y 6 salame» → [(producto, 10), (producto, 6)]. None si no es una llegada."""
    import re
    m = re.match(_LLEGADA, texto.strip(), re.I)
    if not m:
        return None
    out, faltan = [], []
    for parte in re.split(r",|;|\sy\s|\n", m.group(1)):
        m2 = re.match(r"\s*(\d+(?:[.,]\d+)?)\s+(?:de\s+)?(.+?)\s*$", parte)
        if not m2:
            continue
        p = buscar(con, m2.group(2))
        (out.append((p, float(m2.group(1).replace(",", ".")))) if p else faltan.append(m2.group(2).strip()))
    return {"items": out, "faltan": faltan}


def sugerencias(con):
    """Para productos del stock sin factura vinculada: la línea de factura que más se le parece."""
    from .proveedores import nombre as nombre_prov
    lineas = con.execute("SELECT l.rut, l.descripcion, MAX(COALESCE(l.texto, l.descripcion)) texto FROM factura_linea l "
                         "WHERE NOT EXISTS (SELECT 1 FROM vinculo v WHERE v.rut=l.rut AND v.clave=l.descripcion) GROUP BY 1, 2").fetchall()
    out = []
    for p in productos(con):
        if con.execute("SELECT 1 FROM vinculo WHERE tipo='producto' AND destino=?", (p,)).fetchone():
            continue
        pal = set(F._norm(p).split())
        mejor = None
        for ln in lineas:
            k = set(ln["descripcion"].split())
            score = len(pal & k) / len(pal) if pal else 0
            if score >= 0.99 and (not mejor or len(k) < len(mejor[1]["descripcion"].split())):
                mejor = (score, ln)
        if mejor:
            ln = mejor[1]
            out.append({"producto": p, "rut": ln["rut"], "clave": ln["descripcion"], "texto": ln["texto"], "proveedor": nombre_prov(con, ln["rut"])})
    return out


def vista_previa(con, cfg, filas):
    """Qué va a cambiar al guardar un conteo: diferencias contra lo esperado."""
    esp = {x["producto"]: x for x in estado(con, cfg)}
    difs = []
    for f in filas:
        e = esp.get(f["producto"])
        if e and abs(f["cantidad"] - e["esperado"]) >= 1:
            difs.append((f["producto"], e["esperado"], f["cantidad"]))
    return difs



# ---------------------------------------------------------------- facturas dudosas: el bot le pregunta a Javi

STOCK_CATEGORIAS = ("pasteleria", "sandwiches", "bebidas")      # facturas de estas categorías traen productos del stock


def dudas_factura(con, tipo_doc, rut, folio, categoria=None):
    """Líneas de una factura que el bot no puede sumar al stock con seguridad:
    - «mixta»: la línea junta productos (barras veganas = vegansitos + barras): hay que decir cuántos de cada uno.
    - «nueva»: línea sin vincular de un proveedor que trae productos del stock, o que se parece a un producto del stock."""
    from .proveedores import sugerir
    stock = set(productos(con))
    del_prov = [r[0] for r in con.execute("SELECT DISTINCT destino FROM vinculo WHERE rut=? AND tipo='producto'", (rut,))]
    out = []
    for ln in con.execute("SELECT n, descripcion, COALESCE(texto, descripcion) texto, cantidad FROM factura_linea "
                          "WHERE tipo_doc=? AND rut=? AND folio=? ORDER BY n", (tipo_doc, rut, folio)).fetchall():
        k = ln["descripcion"]
        mx = con.execute("SELECT productos FROM vinculo_mixto WHERE rut=? AND clave=?", (rut, k)).fetchone()
        if mx:
            if not con.execute("SELECT 1 FROM factura_reparto WHERE tipo_doc=? AND rut=? AND folio=? AND clave=?", (tipo_doc, rut, folio, k)).fetchone():
                out.append({"tipo": "mixta", "clave": k, "texto": ln["texto"], "cantidad": ln["cantidad"], "opciones": mx["productos"].split("|")})
            continue
        if con.execute("SELECT 1 FROM vinculo WHERE rut=? AND clave=?", (rut, k)).fetchone() or \
           con.execute("SELECT 1 FROM linea_sin_stock WHERE rut=? AND clave=?", (rut, k)).fetchone():
            continue
        sg = sugerir(con, k)
        parecido = sg["destino"] if sg and sg["tipo"] == "producto" and sg["destino"] in stock else None
        pal = set(F._norm(ln["texto"] or k).split()) | set(k.split())
        if not parecido:       # todas las palabras de un producto del stock están en la línea
            cand = [p for p in stock if set(F._norm(p).split()) <= pal]
            parecido = max(cand, key=len) if cand else None
        if not del_prov and not parecido and categoria not in STOCK_CATEGORIAS:
            continue                       # proveedor de insumos (leche, vasos): no es del stock
        opciones = ([parecido] if parecido else []) + [p for p in del_prov if p != parecido and p in stock]
        opciones += [p for p in sorted(stock) if p not in opciones and pal & set(F._norm(p).split())]
        out.append({"tipo": "nueva", "clave": k, "texto": ln["texto"], "cantidad": ln["cantidad"], "opciones": opciones[:6]})
    return out


def resolver_linea(con, tipo_doc, rut, folio, clave, cantidad_linea, items):
    """Javi dijo qué llegó en una línea: [(producto, unidades)]. Un producto: queda vinculado para siempre (con cuántas
    unidades trae cada una de la factura). Varios: la línea queda marcada como mixta y se guarda el reparto de esta factura."""
    from .proveedores import vincular
    items = [(p, q) for p, q in items if q > 0]
    if not items:
        return
    total = sum(q for _, q in items)
    divisor = total / cantidad_linea if cantidad_linea else 1
    ahora = datetime.now().isoformat(timespec="seconds")
    if len(items) == 1 and not con.execute("SELECT 1 FROM vinculo_mixto WHERE rut=? AND clave=?", (rut, clave)).fetchone():
        vincular(con, rut, clave, "producto", items[0][0], divisor)
        return
    previo = con.execute("SELECT productos FROM vinculo_mixto WHERE rut=? AND clave=?", (rut, clave)).fetchone()
    lista = [p for p in (previo["productos"].split("|") if previo else []) if p]
    lista += [p for p, _ in items if p not in lista]
    con.execute("INSERT OR REPLACE INTO vinculo_mixto VALUES (?,?,?)", (rut, clave, "|".join(lista)))
    if not con.execute("SELECT 1 FROM vinculo WHERE rut=? AND clave=?", (rut, clave)).fetchone():
        vincular(con, rut, clave, "producto", items[0][0], divisor)       # el costo por unidad sale de la línea
    con.execute("DELETE FROM factura_reparto WHERE tipo_doc=? AND rut=? AND folio=? AND clave=?", (tipo_doc, rut, folio, clave))
    con.executemany("INSERT INTO factura_reparto VALUES (?,?,?,?,?,?,?)", [(tipo_doc, rut, folio, clave, p, q, ahora) for p, q in items])
    con.commit()


def sin_stock(con, rut, clave):
    con.execute("INSERT OR IGNORE INTO linea_sin_stock VALUES (?,?)", (rut, clave))
    con.commit()
