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
            con.execute("INSERT OR REPLACE INTO fudo_item(id,venta_id,producto_id,producto,categoria,cantidad,precio,cancelado,creado) "
                        "VALUES (?,?,?,?,?,?,?,?,?)",
                        (int(r["id"]), int(v["id"]), int(pr["id"]) if pr else None,
                         ((prod or {}).get("attributes") or {}).get("name"), cat, _num(ia.get("quantity")), _num(ia.get("price")),
                         1 if ia.get("canceled") else 0, ia.get("createdAt")))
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


INCLUIR = "items,items.product,items.product.productCategory,payments,payments.paymentMethod,discounts"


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
    for p in datos:
        a = p.get("attributes") or {}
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
    con.commit()
    return len(datos)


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
    try:
        res["ventas"] = sincronizar_ventas(con, cl, hoy - timedelta(days=3), hoy)
        ult_p = _param(con, "fudo_productos")
        if not ult_p or (ahora.replace(tzinfo=None) - datetime.fromisoformat(ult_p)).total_seconds() > 3600:
            res["productos"] = sincronizar_productos(con, cl, hoy)
            _marcar(con, "fudo_productos", ahora.replace(tzinfo=None).isoformat(timespec="seconds"))
        hist = _param(con, "fudo_historico_hasta")          # la carga histórica avanza hacia atrás, un mes por vuelta
        inicio = con.execute("SELECT MIN(fecha) FROM venta_hora").fetchone()[0] or (hoy - timedelta(days=365)).isoformat()
        tope = date.fromisoformat(hist) if hist else hoy - timedelta(days=3)
        if tope.isoformat() > inicio:
            desde = max(date.fromisoformat(inicio), (tope - timedelta(days=31)))
            res["historico"] = (desde.isoformat(), sincronizar_ventas(con, cl, desde, tope - timedelta(days=1)))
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


def estado(con):
    return {"ultimo": _param(con, "fudo_ultimo"), "error": _param(con, "fudo_error"), "historico_hasta": _param(con, "fudo_historico_hasta"),
            "ventas": con.execute("SELECT COUNT(*) FROM fudo_venta").fetchone()[0],
            "items": con.execute("SELECT COUNT(*) FROM fudo_item").fetchone()[0],
            "productos": con.execute("SELECT COUNT(*) FROM fudo_producto").fetchone()[0],
            "rango": con.execute("SELECT MIN(fecha), MAX(fecha) FROM fudo_venta").fetchone()}
