"""Conexión con la API de FUDO (plan Pro, v1alpha1).

Por ahora solo lee (el cliente rechaza cualquier método que no sea GET): ventas con sus ítems, pagos y descuentos,
productos con precio, costo y stock, y clientes. Todo se guarda tal cual en tablas fudo_* para comparar contra los Excel
durante 2 semanas antes de que la API pase a ser la fuente oficial del panel.

Autenticación: POST https://auth.fu.do/api con apiKey y apiSecret → token de 24 horas. Paginación de hasta 500.
Si FUDO responde 429, se espera lo que indica y se reintenta."""
import json
import logging
import time
from datetime import date, datetime, timedelta, timezone
from zoneinfo import ZoneInfo

import httpx

AUTH = "https://auth.fu.do/api"
API = "https://api.fu.do/v1alpha1"
ZONA = ZoneInfo("America/Santiago")
log = logging.getLogger("lazzy.fudo")


class ErrorFudo(Exception):
    pass


class Cliente:
    def __init__(self, api_key, api_secret, http=httpx):
        self.key, self.secret, self.http = api_key, api_secret, http
        self.token, self.vence = None, 0
        self.llamadas = 0

    def autenticar(self):
        r = self.http.post(AUTH, json={"apiKey": self.key, "apiSecret": self.secret}, timeout=30,
                           headers={"Accept": "application/json", "Content-Type": "application/json"})
        if r.status_code >= 400:
            raise ErrorFudo("FUDO no aceptó la API Key y el API Secret. Revisa que estén bien copiados y que el usuario esté activo.")
        j = r.json()
        self.token = j.get("token")
        try:
            self.vence = int(j.get("exp") or 0)
        except (TypeError, ValueError):
            self.vence = 0
        self.vence = self.vence or int(time.time()) + 23 * 3600
        if not self.token:
            raise ErrorFudo("FUDO respondió sin token.")

    def get(self, ruta, params=None):
        """Solo lectura. Renueva el token 10 minutos antes de que venza y respeta el «espera X segundos» de FUDO."""
        for intento in range(6):
            if not self.token or time.time() > self.vence - 600:
                self.autenticar()
            r = self.http.get(API + ruta, params=params or {}, timeout=60,
                              headers={"Authorization": f"Bearer {self.token}", "Accept": "application/json"})
            self.llamadas += 1
            if r.status_code == 401 and intento == 0:
                self.token = None
                continue
            if r.status_code == 429:
                espera = int(r.headers.get("Retry-After") or 0) or 5 * (intento + 1)
                time.sleep(min(espera, 60))
                continue
            if r.status_code >= 500:
                time.sleep(3 * (intento + 1))
                continue
            if r.status_code >= 400:
                raise ErrorFudo(f"FUDO respondió {r.status_code} en {ruta}: {r.text[:200]}")
            return r.json()
        raise ErrorFudo(f"FUDO no respondió bien en {ruta} después de varios intentos.")

    def todo(self, ruta, params=None, tamano=500, maximo=200):
        """Recorre todas las páginas. Devuelve (data, included)."""
        datos, incl = [], {}
        for n in range(1, maximo + 1):
            p = dict(params or {}, **{"page[size]": tamano, "page[number]": n})
            j = self.get(ruta, p)
            d = j.get("data") or []
            datos += d
            for x in j.get("included") or []:
                incl[(str(x.get("type", "")).lower(), str(x.get("id")))] = x
            if len(d) < tamano:
                break
        return datos, incl


def cliente(con=None):
    from .claves import leer
    c = leer()
    if not c.get("FUDO_API_KEY") or not c.get("FUDO_API_SECRET"):
        return None
    return Cliente(c["FUDO_API_KEY"], c["FUDO_API_SECRET"])


def probar(api_key, api_secret, http=httpx):
    """Prueba las credenciales: autentica y trae 1 venta y 1 producto."""
    cl = Cliente(api_key, api_secret, http)
    cl.autenticar()
    v = cl.get("/sales", {"page[size]": 1, "sort": "-createdAt"})
    p = cl.get("/products", {"page[size]": 1})
    return {"ventas": bool(v.get("data")), "productos": bool(p.get("data"))}


# ---------------------------------------------------------------- utilidades JSON:API

def _rel(obj, nombre):
    d = ((obj.get("relationships") or {}).get(nombre) or {}).get("data")
    return d


def _ids(obj, nombre):
    d = _rel(obj, nombre)
    if d is None:
        return []
    return d if isinstance(d, list) else [d]


def _num(x):
    try:
        return float(x)
    except (TypeError, ValueError):
        return None


def _local(iso):
    """'2026-12-07T15:04:05Z' (UTC) → datetime en hora de Chile."""
    if not iso:
        return None
    d = datetime.fromisoformat(iso.replace("Z", "+00:00"))
    if d.tzinfo is None:
        d = d.replace(tzinfo=timezone.utc)
    return d.astimezone(ZONA)


def _utc(d):
    return d.astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


# ---------------------------------------------------------------- sincronización

def guardar_ventas(con, datos, incl):
    """Guarda ventas, ítems, pagos y descuentos tal como vienen (más el JSON completo de la venta)."""
    n = 0
    for v in datos:
        a = v.get("attributes") or {}
        cerr = _local(a.get("closedAt"))
        crea = _local(a.get("createdAt"))
        cli = _rel(v, "customer")
        con.execute("INSERT OR REPLACE INTO fudo_venta(id,creado,cerrado,fecha,hora,estado,tipo,total,personas,cliente_id,json,sincronizado) "
                    "VALUES (?,?,?,?,?,?,?,?,?,?,?,?)",
                    (int(v["id"]), crea.isoformat() if crea else None, cerr.isoformat() if cerr else None,
                     (cerr or crea).date().isoformat() if (cerr or crea) else None, (cerr or crea).hour if (cerr or crea) else None,
                     a.get("saleState"), a.get("saleType"), _num(a.get("total")), a.get("people"),
                     int(cli["id"]) if cli else None, json.dumps(v, ensure_ascii=False), datetime.now().isoformat(timespec="seconds")))
        con.execute("DELETE FROM fudo_item WHERE venta_id=?", (int(v["id"]),))
        for r in _ids(v, "items"):
            it = incl.get(("item", str(r["id"]))) or {}
            ia = it.get("attributes") or {}
            pr = _rel(it, "product")
            prod = incl.get(("product", str(pr["id"]))) if pr else None
            cat = None
            if prod:
                pc = _rel(prod, "productCategory")
                cat = ((incl.get(("productcategory", str(pc["id"]))) or {}).get("attributes") or {}).get("name") if pc else None
            con.execute("INSERT OR REPLACE INTO fudo_item(id,venta_id,producto_id,producto,categoria,cantidad,precio,cancelado,creado,padre_id) "
                        "VALUES (?,?,?,?,?,?,?,?,?,NULL)",
                        (int(r["id"]), int(v["id"]), int(pr["id"]) if pr else None,
                         ((prod or {}).get("attributes") or {}).get("name"), cat, _num(ia.get("quantity")), _num(ia.get("price")),
                         1 if ia.get("canceled") else 0, ia.get("createdAt")))
            for sr in _ids(it, "subitems"):         # adicionales (leche vegetal, shot extra): se guardan colgando del ítem
                sub = incl.get(("subitem", str(sr["id"]))) or {}
                sa = sub.get("attributes") or {}
                sp = _rel(sub, "product")
                sprod = incl.get(("product", str(sp["id"]))) if sp else None
                scat = None
                if sprod:
                    spc = _rel(sprod, "productCategory")
                    scat = ((incl.get(("productcategory", str(spc["id"]))) or {}).get("attributes") or {}).get("name") if spc else None
                con.execute("INSERT OR REPLACE INTO fudo_item(id,venta_id,producto_id,producto,categoria,cantidad,precio,cancelado,creado,padre_id) "
                            "VALUES (?,?,?,?,?,?,?,?,?,?)",
                            (-int(sr["id"]), int(v["id"]), int(sp["id"]) if sp else None, ((sprod or {}).get("attributes") or {}).get("name"),
                             scat, _num(sa.get("quantity")), _num(sa.get("price")), 1 if (sa.get("canceled") or ia.get("canceled")) else 0,
                             sa.get("createdAt"), int(r["id"])))
        con.execute("DELETE FROM fudo_pago WHERE venta_id=?", (int(v["id"]),))
        for r in _ids(v, "payments"):
            p = incl.get(("payment", str(r["id"]))) or {}
            pa = p.get("attributes") or {}
            pm = _rel(p, "paymentMethod")
            medio = ((incl.get(("paymentmethod", str(pm["id"]))) or {}).get("attributes") or {}).get("name") if pm else None
            con.execute("INSERT OR REPLACE INTO fudo_pago(id,venta_id,medio,monto,cancelado) VALUES (?,?,?,?,?)",
                        (int(r["id"]), int(v["id"]), medio, _num(pa.get("amount")), 1 if pa.get("canceled") else 0))
        con.execute("DELETE FROM fudo_descuento WHERE venta_id=?", (int(v["id"]),))
        for r in _ids(v, "discounts"):
            d = incl.get(("discount", str(r["id"]))) or {}
            da = d.get("attributes") or {}
            it = _rel(d, "item")
            con.execute("INSERT OR REPLACE INTO fudo_descuento(id,venta_id,item_id,monto,porcentaje,cancelado) VALUES (?,?,?,?,?,?)",
                        (int(r["id"]), int(v["id"]), int(it["id"]) if it else None, _num(da.get("amount")), _num(da.get("percentage")),
                         1 if da.get("canceled") else 0))
        n += 1
    con.commit()
    return n


INCLUIR = ("items,items.product,items.product.productCategory,items.subitems,items.subitems.product,"
           "items.subitems.product.productCategory,payments,payments.paymentMethod,discounts")
VERSION = "2"          # si cambia lo que se trae, la historia se vuelve a cargar


def sincronizar_ventas(con, cl, desde, hasta):
    """Ventas cerradas entre dos días (hora de Chile), ambos incluidos."""
    a = datetime.combine(desde, datetime.min.time(), ZONA)
    b = datetime.combine(hasta + timedelta(days=1), datetime.min.time(), ZONA)
    datos, incl = cl.todo("/sales", {"filter[closedAt]": f"and(gte.{_utc(a)},lt.{_utc(b)})", "include": INCLUIR, "sort": "closedAt"})
    return guardar_ventas(con, datos, incl)


def sincronizar_productos(con, cl, hoy=None):
    """Productos con precio, costo y stock; además deja una foto diaria del stock (para medir merma)."""
    hoy = hoy or datetime.now(ZONA).date()
    datos, incl = cl.todo("/products", {"include": "productCategory"})
    antes = {r["id"]: r["precio"] for r in con.execute("SELECT id, precio FROM fudo_producto")}
    cambios = []
    for p in datos:
        a = p.get("attributes") or {}
        nuevo, viejo = _num(a.get("price")), antes.get(int(p["id"]))
        if viejo and nuevo and abs(nuevo - viejo) >= 1 and a.get("active") is not False:
            cambios.append((a.get("name"), viejo, nuevo))
        pc = _rel(p, "productCategory")
        cat = ((incl.get(("productcategory", str(pc["id"]))) or {}).get("attributes") or {}).get("name") if pc else None
        con.execute("INSERT OR REPLACE INTO fudo_producto(id,nombre,categoria,precio,costo,stock,stock_min,control_stock,activo,actualizado) "
                    "VALUES (?,?,?,?,?,?,?,?,?,?)",
                    (int(p["id"]), a.get("name"), cat, _num(a.get("price")), _num(a.get("cost")), _num(a.get("stock")),
                     _num(a.get("minStock")), 1 if a.get("stockControl") else 0, 0 if a.get("active") is False else 1,
                     datetime.now().isoformat(timespec="seconds")))
        if a.get("stockControl") and a.get("stock") is not None:
            con.execute("INSERT OR REPLACE INTO fudo_stock_foto(fecha,producto_id,producto,stock) VALUES (?,?,?,?)",
                        (hoy.isoformat(), int(p["id"]), a.get("name"), _num(a.get("stock"))))
    if cambios:
        precio_cambiado(con, cambios)
    con.commit()
    return len(datos)


def precio_cambiado(con, cambios, cuando=None):
    """Un precio cambió en el catálogo de FUDO: queda en el Historial de cambios con su fecha exacta (el asesor lo
    mide desde ahí) y se avisa a Guille."""
    from . import seguimiento as SG
    cuando = cuando or datetime.now(ZONA).replace(tzinfo=None)
    try:
        from .alias import mapa
        alias = mapa(con)
    except Exception:
        alias = {}
    lineas = []
    for nombre, viejo, nuevo in cambios:
        p = alias.get(nombre, nombre)
        SG.crear(con, cuando.date().isoformat(), "precio", p, f"{p}: de ${round(viejo):,} a ${round(nuevo):,}".replace(",", "."),
                 {"antes": round(viejo), "ahora": round(nuevo), "fuente": "catálogo de FUDO", "hora": cuando.strftime("%H:%M")})
        lineas.append(f"• {p}: de ${round(viejo):,} a ${round(nuevo):,}".replace(",", "."))
    SG.notificar(con, "💲 Cambió el precio en FUDO:\n" + "\n".join(lineas) + "\n\nQuedó en Historial de cambios; el asesor mide el efecto "
                      "a las 2 y 4 semanas.", para="guille")


def precios_catalogo(con):
    """Precio de carta con IVA de cada producto activo según el catálogo de FUDO, con el nombre que usa el panel."""
    try:
        from .alias import mapa
        alias = mapa(con)
        return {alias.get(r["nombre"], r["nombre"]): r["precio"] for r in con.execute(
            "SELECT nombre, precio FROM fudo_producto WHERE activo=1 AND precio > 0")}
    except Exception:
        return {}


def _marcar(con, clave, valor):
    con.execute("INSERT OR REPLACE INTO parametro VALUES (?, ?)", (clave, valor))
    con.commit()


def _param(con, clave):
    r = con.execute("SELECT valor FROM parametro WHERE clave=?", (clave,)).fetchone()
    return r[0] if r else None


def ciclo(con, ahora=None, cl=None):
    """Lo que corre el bot cada 15 minutos: ventas de los últimos 3 días, productos una vez por hora y, si falta, la
    carga histórica de a un mes por vuelta (para no pasar el límite de consultas)."""
    cl = cl or cliente(con)
    if not cl:
        return None
    ahora = ahora or datetime.now(ZONA)
    hoy = ahora.date()
    res = {"ventas": 0, "productos": None, "historico": None}
    if _param(con, "fudo_version") != VERSION:
        con.execute("DELETE FROM parametro WHERE clave='fudo_historico_hasta'")
        _marcar(con, "fudo_version", VERSION)
    try:
        res["ventas"] = sincronizar_ventas(con, cl, hoy - timedelta(days=3), hoy)
        recientes = (hoy - timedelta(days=7)).isoformat()
        oficial = _param(con, "fudo_oficial") or pasar_a_oficial(con, recientes)
        if oficial:     # a las tablas del panel pasan solo días cerrados; el día en curso se lee directo de la API
            aplicar(con, (hoy - timedelta(days=3)).isoformat(), (hoy - timedelta(days=1)).isoformat(), recientes)
            for t in ("venta_hora", "venta_producto", "venta_medio_pago", "venta_origen"):
                con.execute(f"DELETE FROM {t} WHERE fecha >= ?", (hoy.isoformat(),))
            con.commit()
        ult_p = _param(con, "fudo_productos")
        if not ult_p or (ahora.replace(tzinfo=None) - datetime.fromisoformat(ult_p)).total_seconds() > 3600:
            res["productos"] = sincronizar_productos(con, cl, hoy)
            _marcar(con, "fudo_productos", ahora.replace(tzinfo=None).isoformat(timespec="seconds"))
        if oficial:
            res["stock"] = stock_diario(con, ahora.replace(tzinfo=None), cl)
        hist = _param(con, "fudo_historico_hasta")          # la carga histórica avanza hacia atrás, un mes por vuelta
        inicio = con.execute("SELECT MIN(fecha) FROM venta_hora").fetchone()[0] or (hoy - timedelta(days=365)).isoformat()
        tope = date.fromisoformat(hist) if hist else hoy - timedelta(days=3)
        if tope.isoformat() > inicio:
            desde = max(date.fromisoformat(inicio), (tope - timedelta(days=31)))
            res["historico"] = (desde.isoformat(), sincronizar_ventas(con, cl, desde, tope - timedelta(days=1)))
            if oficial:
                aplicar(con, desde.isoformat(), (tope - timedelta(days=1)).isoformat(), recientes)
            _marcar(con, "fudo_historico_hasta", desde.isoformat())
        _marcar(con, "fudo_ultimo", ahora.replace(tzinfo=None).isoformat(timespec="seconds"))
        _marcar(con, "fudo_error", "")
    except Exception as e:
        _marcar(con, "fudo_error", f"{ahora.replace(tzinfo=None).isoformat(timespec='minutes')}: {e}"[:400])
        raise
    return res


# ---------------------------------------------------------------- comparación con los Excel

def comparar(con, dias=31, hoy=None):
    """Día por día: venta y número de ventas según los Excel de FUDO (venta_hora) contra la API (ventas cerradas)."""
    hoy = hoy or date.today()
    desde = (hoy - timedelta(days=dias)).isoformat()
    excel = {r["fecha"]: (r["b"], r["t"]) for r in con.execute(
        "SELECT fecha, SUM(bruto) b, SUM(tickets) t FROM venta_hora WHERE fecha >= ? GROUP BY fecha", (desde,))}
    api = {r["fecha"]: (r["b"], r["t"]) for r in con.execute(
        "SELECT fecha, SUM(total) b, COUNT(*) t FROM fudo_venta WHERE fecha >= ? AND estado='CLOSED' GROUP BY fecha", (desde,))}
    out = []
    for f in sorted(set(excel) | set(api), reverse=True):
        e, a = excel.get(f), api.get(f)
        out.append({"fecha": f, "excel": e[0] if e else None, "excel_n": e[1] if e else None, "api": a[0] if a else None,
                    "api_n": a[1] if a else None, "dif": (a[0] - e[0]) if a and e else None})
    return out


def oficial(con):
    """La API ya es la fuente de ventas y stock y está funcionando (si se cae, vuelven los recordatorios de los Excel)."""
    return bool(_param(con, "fudo_oficial")) and activa(con)


def estado(con):
    return {"oficial": _param(con, "fudo_oficial"), "verificacion": json.loads(_param(con, "fudo_verificacion") or "null"),
            "pendiente": json.loads(_param(con, "fudo_oficial_pendiente") or "null"), "activa": activa(con),
            "distintos": [x for x in (_param(con, "fudo_distintos") or "").split(",") if x],
            "ultimo": _param(con, "fudo_ultimo"), "error": _param(con, "fudo_error"), "historico_hasta": _param(con, "fudo_historico_hasta"),
            "ventas": con.execute("SELECT COUNT(*) FROM fudo_venta").fetchone()[0],
            "items": con.execute("SELECT COUNT(*) FROM fudo_item").fetchone()[0],
            "productos": con.execute("SELECT COUNT(*) FROM fudo_producto").fetchone()[0],
            "rango": con.execute("SELECT MIN(fecha), MAX(fecha) FROM fudo_venta").fetchone()}



# ---------------------------------------------------------------- de la API a las tablas del panel

def _bruto_item(r):
    """En la API, «price» del ítem es el total de la línea (cantidad × precio unitario), con IVA."""
    return r["precio"] or 0


def derivar(con, desde, hasta, hora_por="apertura", alias=None):
    """Arma, desde las ventas de la API, lo mismo que traían los Excel: venta por hora (a precio de lista, más una fila de
    descuentos en la hora -1 para que el día sume lo cobrado), venta por producto, por medio de pago y por origen."""
    if alias is None:
        try:
            from .alias import mapa
            alias = mapa(con)
        except Exception:
            alias = {}
    ventas = con.execute("SELECT * FROM fudo_venta WHERE estado='CLOSED' AND fecha BETWEEN ? AND ?", (desde, hasta)).fetchall()
    hora, prod, medio, origen, cobrado, lista = {}, {}, {}, {}, {}, {}
    for v in ventas:
        f = v["fecha"]
        h = v["hora"] if hora_por == "cierre" or not v["creado"] else int(v["creado"][11:13])   # FUDO agrupa por hora de apertura
        items = con.execute("SELECT * FROM fudo_item WHERE venta_id=? AND cancelado=0", (v["id"],)).fetchall()
        b = sum(_bruto_item(r) for r in items)
        k = (f, h)
        hb, ht = hora.get(k, (0, 0))
        hora[k] = (hb + b, ht + 1)
        lista[f] = lista.get(f, 0) + b
        cobrado[f] = cobrado.get(f, 0) + (v["total"] or 0)
        for r in items:
            if (r["producto"] or "").strip() in ("", "-", "None") or r["padre_id"] is not None:   # como el Excel: adicionales y partes de combos no son producto vendido
                continue
            nombre = alias.get(r["producto"], r["producto"])
            kk = (f, r["categoria"] or "", nombre)
            q, m = prod.get(kk, (0, 0))
            prod[kk] = (q + (r["cantidad"] or 0), m + _bruto_item(r))
        for p in con.execute("SELECT medio, monto FROM fudo_pago WHERE venta_id=? AND cancelado=0", (v["id"],)):
            km = (f, p["medio"] or "Otro")
            mb, mt = medio.get(km, (0, 0))
            medio[km] = (mb + (p["monto"] or 0), mt + 1)
        ko = (f, "Delivery" if v["tipo"] == "DELIVERY" else "Mostrador")
        ob, ot = origen.get(ko, (0, 0))
        origen[ko] = (ob + b, ot + 1)
    desc = {f: lista[f] - cobrado[f] for f in lista if lista[f] - cobrado[f] > 0.5}
    return {"hora": hora, "producto": prod, "medio": medio, "origen": origen, "descuento": desc, "dias": sorted(lista)}


def aplicar(con, desde, hasta, recientes=None):
    """La API es la fuente oficial: reemplaza venta_hora, venta_producto, venta_medio_pago y venta_origen de esos días.
    Desde «recientes» en adelante la API manda siempre (ahí puede haber ventas anuladas después). Antes, un día que ya
    tenía Excel solo se reemplaza si el total calza: si no calza, se deja el Excel y se cuenta como diferencia."""
    d = derivar(con, desde, hasta)
    api = {}
    for v in con.execute("SELECT fecha, SUM(total) t FROM fudo_venta WHERE estado='CLOSED' AND fecha BETWEEN ? AND ? GROUP BY fecha", (desde, hasta)):
        api[v["fecha"]] = v["t"] or 0
    dias, distintos = [], []
    for f in d["dias"]:
        ex = con.execute("SELECT SUM(bruto) FROM venta_hora WHERE fecha=?", (f,)).fetchone()[0]
        if recientes and f < recientes and ex is not None and abs(ex - api.get(f, 0)) > 1:
            distintos.append(f)
            continue
        dias.append(f)
    for f in dias:
        for t in ("venta_hora", "venta_producto", "venta_medio_pago", "venta_origen"):
            con.execute(f"DELETE FROM {t} WHERE fecha=?", (f,))
    ok = set(dias)
    con.executemany("INSERT INTO venta_hora VALUES (?,?,?,?)", [(f, h, round(x), n) for (f, h), (x, n) in d["hora"].items() if f in ok])
    con.executemany("INSERT INTO venta_hora VALUES (?,-1,?,0)", [(f, -round(x)) for f, x in d["descuento"].items() if f in ok])
    con.executemany("INSERT OR REPLACE INTO venta_producto VALUES (?,?,?,?,?)",
                    [(f, c, p, q, round(m)) for (f, c, p), (q, m) in d["producto"].items() if f in ok])
    con.executemany("INSERT INTO venta_medio_pago VALUES (?,?,?,?)", [(f, m, round(x), n) for (f, m), (x, n) in d["medio"].items() if f in ok])
    con.executemany("INSERT INTO venta_origen VALUES (?,?,?,?)", [(f, o, round(x), n) for (f, o), (x, n) in d["origen"].items() if f in ok])
    if distintos:
        prev = set(filter(None, (_param(con, "fudo_distintos") or "").split(",")))
        con.execute("INSERT OR REPLACE INTO parametro VALUES ('fudo_distintos', ?)", (",".join(sorted(prev | set(distintos))),))
    con.commit()
    return len(dias)


def _calza(v):
    """«N de N iguales» en todas las comparaciones."""
    import re
    for k in ("horas_apertura", "productos", "medios", "origen", "descuentos"):
        m = re.match(r"(\d+) de (\d+)", v.get(k, ""))
        if not m or m.group(1) != m.group(2):
            return False
    return True


def pasar_a_oficial(con, recientes):
    """Una sola vez: si lo que arma la API calza en todo con lo que había de los Excel, la API pasa a ser la fuente y se
    aplica a toda la historia que ya trajo. Deja guardada la verificación (después ya no hay Excel contra qué comparar)."""
    rg = con.execute("SELECT MIN(f.fecha), MAX(f.fecha) FROM fudo_venta f WHERE EXISTS "
                     "(SELECT 1 FROM venta_producto v WHERE v.fecha=f.fecha)").fetchone()
    if not rg or not rg[0]:
        return None
    v = verificar(con, rg[0], rg[1])
    resumen = {k: v[k] for k in ("horas_apertura", "productos", "medios", "origen", "descuentos")}
    resumen["rango"] = f"{rg[0]} al {rg[1]}"
    if not _calza(v):
        _marcar(con, "fudo_oficial_pendiente", json.dumps(resumen, ensure_ascii=False))
        return None
    ini, fin = con.execute("SELECT MIN(fecha), MAX(fecha) FROM fudo_venta").fetchone()
    aplicar(con, ini, fin, recientes)
    hoy = datetime.now(ZONA).replace(tzinfo=None).isoformat(timespec="minutes")
    _marcar(con, "fudo_verificacion", json.dumps(resumen, ensure_ascii=False))
    _marcar(con, "fudo_oficial", hoy)
    con.execute("DELETE FROM parametro WHERE clave='fudo_oficial_pendiente'")
    con.commit()
    return hoy


def activa(con, ahora=None):
    """La API está funcionando: tiene claves y sincronizó bien en las últimas 3 horas."""
    u = _param(con, "fudo_ultimo")
    if not u:
        return False
    ahora = (ahora or datetime.now(ZONA)).replace(tzinfo=None)
    return (ahora - datetime.fromisoformat(u)).total_seconds() < 3 * 3600


def stock_diario(con, ahora, cl=None):
    """Cada mañana, antes de abrir (5:00 a 9:00), el stock de FUDO pasa a ser el punto de partida del panel (Javi lo
    mantiene en FUDO: suma lo que llega y descuenta lo que se bota). Antes de guardarlo se compara con lo que calculó
    el panel (facturas + llegadas − ventas − merma anotada): si no calza, se avisa qué producto y cuánto."""
    from . import finance as F
    from . import seguimiento as S
    from . import stock as ST
    hoy = ahora.date()
    if not 5 <= ahora.hour < 9:
        return None
    if con.execute("SELECT 1 FROM stock_conteo WHERE fecha=? AND origen='archivo' LIMIT 1", (hoy.isoformat(),)).fetchone():
        return None
    if cl:
        sincronizar_productos(con, cl, hoy)
    try:
        from .alias import mapa
        alias = mapa(con)
    except Exception:
        alias = {}
    filas = [{"producto": alias.get(r["nombre"], r["nombre"]), "cantidad": r["stock"], "minimo": r["stock_min"]} for r in con.execute(
        "SELECT nombre, stock, stock_min FROM fudo_producto WHERE control_stock=1 AND activo=1 AND stock IS NOT NULL")]
    if not filas:
        return None
    corte = (hoy - timedelta(days=1)).isoformat()
    difs = [] if ST._faltan_dias(ST.ventas_hasta(con), corte) else ST.vista_previa(con, F.load_cfg(con), filas)
    r = ST.guardar(con, filas, fecha=hoy.isoformat(), corte=corte)
    if difs:
        _marcar(con, "stock_dif", json.dumps({"fecha": hoy.isoformat(), "difs": difs}, ensure_ascii=False))
        lineas = [f"• {p}: el panel calculó {max(e, 0):g}, FUDO tiene {c:g} ({'faltan' if c < e else 'sobran'} {abs(c - max(e, 0)):g})"
                  for p, e, c in difs]
        S.notificar(con, "📦 Stock: lo de FUDO de esta mañana no calza con lo que calculó el panel:\n" + "\n".join(lineas[:12])
                    + "\n\nSi faltan: ¿merma sin anotar en el bot (o se descontó en FUDO de más)? Si sobran: ¿llegó algo cuya factura no "
                      "mandaron al bot, o se sumó de más en FUDO? Desde hoy el panel parte de lo que dice FUDO.")
        con.commit()
    faltan = [(p, round(max(e, 0) - c, 1)) for p, e, c in difs if c < e and max(e, 0) - c >= 0.5]
    if faltan:      # red de seguridad: lo que falta sin merma anotada en el bot, se pregunta (no se adivina)
        _marcar(con, f"merma_dudas_{hoy.isoformat()}", json.dumps({"corte": corte, "items": faltan}, ensure_ascii=False))
        k = hoy.strftime("%Y%m%d")
        for i, (p, q) in enumerate(faltan):
            S.notificar(con, f"❓ Faltan {q:g} {p} y no hay merma anotada en el bot. ¿Qué pasó?", para="javi", botones=[[
                {"text": "Vencido", "callback_data": f"mm:{k}:{i}:v"}, {"text": "Regalo", "callback_data": f"mm:{k}:{i}:r"}],
                [{"text": "Se cayó", "callback_data": f"mm:{k}:{i}:c"}, {"text": "No sé / error de conteo", "callback_data": f"mm:{k}:{i}:n"}]])
        con.commit()
    r["diferencias"] = difs
    return r


def stock_fudo(con):
    """Lo que FUDO dice que hay ahora (productos con control de stock), para comparar durante el día con el panel."""
    return {r["nombre"]: r["stock"] for r in con.execute(
        "SELECT nombre, stock FROM fudo_producto WHERE control_stock=1 AND activo=1 AND stock IS NOT NULL")}


def verificar(con, desde, hasta):
    """Compara lo que armaría la API contra lo que hoy tiene el panel (de los Excel), para decidir el cambio."""
    out = {}
    for por in ("apertura", "cierre"):
        d = derivar(con, desde, hasta, por)
        ok = tot = 0
        for (f, h), (x, n) in d["hora"].items():
            r = con.execute("SELECT bruto, tickets FROM venta_hora WHERE fecha=? AND hora=?", (f, h)).fetchone()
            tot += 1
            ok += 1 if r and abs(r["bruto"] - x) < 1 and r["tickets"] == n else 0
        out[f"horas_{por}"] = f"{ok} de {tot} horas iguales"
    d = derivar(con, desde, hasta)
    excel_p = {(r["fecha"], r["producto"]): (r["cantidad"], r["bruto"]) for r in con.execute(
        "SELECT fecha, producto, cantidad, bruto FROM venta_producto WHERE fecha BETWEEN ? AND ?", (desde, hasta))}
    api_p = {}
    for (f, c, p), v in d["producto"].items():
        q, m = api_p.get((f, p), (0, 0))
        api_p[(f, p)] = (q + v[0], m + v[1])
    difs = []
    for k in set(excel_p) | set(api_p):
        e, a = excel_p.get(k, (0, 0)), api_p.get(k, (0, 0))
        if abs(e[0] - a[0]) > 0.01 or abs(e[1] - a[1]) > 1:
            difs.append({"fecha": k[0], "producto": k[1], "excel": e, "api": (a[0], round(a[1]))})
    out["productos"] = f"{len(set(excel_p) | set(api_p)) - len(difs)} de {len(set(excel_p) | set(api_p))} iguales"
    out["productos_dif"] = sorted(difs, key=lambda x: (x["fecha"], x["producto"]))[:40]
    em = {(r["fecha"], r["medio"]): (r["bruto"], r["tickets"]) for r in con.execute(
        "SELECT * FROM venta_medio_pago WHERE fecha BETWEEN ? AND ?", (desde, hasta))}
    mdif = [{"k": k, "excel": em.get(k), "api": (round(v[0]), v[1])} for k, v in d["medio"].items()
            if not em.get(k) or abs(em[k][0] - v[0]) > 1 or em[k][1] != v[1]]
    out["medios"] = f"{len(d['medio']) - len(mdif)} de {len(d['medio'])} iguales"
    out["medios_dif"] = mdif[:15]
    eo = {(r["fecha"], r["origen"]): (r["bruto"], r["tickets"]) for r in con.execute(
        "SELECT * FROM venta_origen WHERE fecha BETWEEN ? AND ?", (desde, hasta))}
    odif = [{"k": k, "excel": eo.get(k), "api": (round(v[0]), v[1])} for k, v in d["origen"].items()
            if not eo.get(k) or abs(eo[k][0] - v[0]) > 1 or eo[k][1] != v[1]]
    out["origen"] = f"{len(d['origen']) - len(odif)} de {len(d['origen'])} iguales"
    out["origen_dif"] = odif[:15]
    ed = {r["fecha"]: -r["bruto"] for r in con.execute("SELECT fecha, bruto FROM venta_hora WHERE hora=-1 AND fecha BETWEEN ? AND ?", (desde, hasta))}
    ddif = [(f, ed.get(f, 0), round(x)) for f, x in d["descuento"].items() if abs(ed.get(f, 0) - x) > 1]
    out["descuentos"] = f"{len(d['descuento']) - len(ddif)} de {len(d['descuento'])} días iguales"
    out["descuentos_dif"] = ddif[:15]
    return out
