"""Panel web. Ejecutar: uvicorn lazzy.web:app  (variables: LAZZY_DB, LAZZY_SECRET, LAZZY_HTTPS=1)."""
import json
import logging
from urllib.parse import quote
import os
import secrets
import time
try:
    import tomllib
except ModuleNotFoundError:  # Python < 3.11
    import tomli as tomllib
from datetime import date, datetime, timedelta
from pathlib import Path

from fastapi import FastAPI, HTTPException, Request
from fastapi.responses import HTMLResponse, RedirectResponse
from fastapi.staticfiles import StaticFiles
from fastapi.templating import Jinja2Templates
from starlette.middleware.sessions import SessionMiddleware

from markupsafe import Markup, escape

from . import finance as F
from . import analisis as A
from . import insights as I
from . import tablero as TB
from . import estado as E
from . import historico as H
from . import carga as CG
from . import gastos as GS
from . import iva as IVA
from . import metas as MT
from . import ofertas as O
from . import simulador as SIM
from . import pedidos as PD
from . import stock as ST
from . import vitrina as VT
from . import proveedores as PV
from . import seguimiento as S
from . import ayuda as AY
from . import rendimiento as RD
from . import contexto as K
from . import en_curso as EC
from . import fudo_api as FA
from .auth import check_password
from .db import connect
from .glosario import CAT_NOMBRE, CATEGORIAS_UI, GLOSARIO, GRUPO_NOMBRE

DB_PATH = os.environ.get("LAZZY_DB", "data/lazzy.db")
app = FastAPI(docs_url=None, redoc_url=None, openapi_url=None)


def _secret():
    if os.environ.get("LAZZY_SECRET"):
        return os.environ["LAZZY_SECRET"]
    p = Path(DB_PATH).with_name("session.secret")
    if not p.exists():
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(secrets.token_hex(32))
        p.chmod(0o600)
    return p.read_text().strip()


app.add_middleware(SessionMiddleware, secret_key=_secret(), max_age=14 * 86400, same_site="lax",
                   https_only=os.environ.get("LAZZY_HTTPS") == "1")
app.mount("/static", StaticFiles(directory=str(Path(__file__).parent / "static")), name="static")
T = Jinja2Templates(directory=str(Path(__file__).parent / "templates"))
T.env.filters["clp"] = lambda x: "—" if x is None else ("-" if x < 0 else "") + f"${abs(x):,.0f}".replace(",", ".")
T.env.filters["num"] = lambda x: f"{x:,.0f}".replace(",", ".")
T.env.filters["pct"] = lambda x, d=1: "—" if x is None else f"{x:.{d}f}".replace(".", ",") + "%"
MESES = "ene feb mar abr may jun jul ago sep oct nov dic".split()
T.env.filters["mes"] = lambda p: f"{MESES[int(p[5:7]) - 1]} {p[:4]}"
T.env.filters["mesl"] = I.mes_largo
T.env.filters["cat"] = lambda c: CAT_NOMBRE.get(c, c) if c else "Sin categoría"
T.env.filters["grupo"] = lambda g: GRUPO_NOMBRE.get(g, "")


def tip(clave):
    """Botón «?» con la explicación en simple de un término del glosario."""
    nombre, texto = GLOSARIO[clave]
    return Markup('<button type="button" class="tip" aria-label="Qué significa {n}"><span class="tip-i" aria-hidden="true">?</span>'
                  '<span class="tip-t" role="tooltip"><b>{n}</b>{t}</span></button>').format(n=nombre, t=texto)


T.env.globals.update(tip=tip, G=GLOSARIO, CATS_UI=CATEGORIAS_UI, GRUPOS=GRUPO_NOMBRE)
# Menú: 8 secciones (como Toast, Square, Lightspeed, MarginEdge, Restaurant365 y Loyverse) con sub-pestañas arriba.
# Ordenado por la pregunta que responde cada sección: qué pasó (Ventas, Productos, Stock, Compras, Resultados),
# qué hacer (Negocio: asesor, ideas, simulador, calendario, decisiones) y cómo se alimenta (Configuración).
NAV = [("Inicio", [("/", "Inicio")]),
       ("Ventas", [("/ventas", "Por día y hora"), ("/turnos", "Por turno")]),
       ("Productos", [("/productos", "Márgenes"), ("/productos?v=precios", "Precios a revisar"), ("/productos?v=combos", "Combos"),
                      ("/seguimiento", "Historial de cambios")]),
       ("Stock", [("/stock", "Inventario")] + ([("/stock?v=vitrina", "Vitrina")] if VT.ACTIVA else []) + [("/stock?v=pedidos", "Pedidos")]),
       ("Compras", [("/compras", "Proveedores y facturas"), ("/insumos", "Insumos"), ("/costos-fijos", "Gastos fijos")]),
       ("Resultados", [("/resultados", "Estado de resultados"), ("/mes", "Cierre del mes"), ("/impuestos", "IVA y F29")]),
       ("Negocio", [("/asesor", "Asesor"), ("/ventas?v=ideas", "Ideas para vender más"), ("/simulador", "Simulador"),
                    ("/calendario", "Calendario y clima"), ("/bitacora", "Bitácora de decisiones"), ("/ficha", "Ficha del negocio")]),
       ("Configuración", [("/cargar", "Subir archivos"), ("/fudo", "Conexión con FUDO"), ("/bot", "Bot de Telegram"), ("/clave", "Usuarios"), ("/ayuda", "Ayuda y guía")])]
# páginas de detalle que viven dentro de una sub-pestaña
DETALLE = {"/receta": "/productos", "/proveedor": "/compras"}


def ubicacion(request, activo=None):
    """(sección, sub-pestaña) de la página actual. La sub-pestaña se elige por ruta y, si la hay, por la vista ?v=."""
    ruta = DETALLE.get(request.url.path, request.url.path)
    if activo:
        ruta = activo
    v = request.query_params.get("v")
    actual = f"{ruta}?v={v}" if v else ruta
    for nombre, subs in NAV:
        for u, t in subs:
            if u == actual:
                return nombre, u
    for nombre, subs in NAV:
        for u, t in subs:
            if u.split("?")[0] == ruta:
                return nombre, u
    return None, None


_con = None
_fails = {}


def db():
    global _con
    if _con is None:
        _con = connect(DB_PATH)
    return _con


class Redirect(HTTPException):
    def __init__(self, url):
        super().__init__(status_code=303, headers={"Location": url})


def user(request: Request):
    if not request.session.get("user"):
        raise Redirect("/login")
    return request.session["user"]


async def form(request: Request):
    user(request)
    f = await request.form()
    if not secrets.compare_digest(str(f.get("csrf", "")), request.session.get("csrf", "x")):
        raise HTTPException(403, "Sesión expirada, recarga la página")
    return f


def volver(f, defecto):
    v = str(f.get("volver") or "")
    return v if v.startswith("/") and not v.startswith("//") else defecto


def page(request, name, **ctx):
    u = request.session.get("user")
    seccion, sub = ubicacion(request, ctx.get("activo"))
    return T.TemplateResponse(request, name, {"user": u, "csrf": request.session.get("csrf"), "cats": F.CATEGORIAS,
                                              "nav": NAV, "seccion": seccion, "sub": sub, "fresc": I.frescura(db()) if u else None,
                                              "pend": _pendientes() if u else None, **ctx})


log = logging.getLogger("lazzy.web")


def _pendientes():
    try:
        return AY.pendientes(db())
    except Exception:       # la campanita nunca debe botar una página
        log.exception("pendientes")
        return []


def month_add(p, n):
    y, m = int(p[:4]), int(p[5:7]) + n
    y, m = y + (m - 1) // 12, (m - 1) % 12 + 1
    return f"{y}-{m:02d}"


def rango(request, con, meses=6):
    ps = F.periodos(con) or [date.today().strftime("%Y-%m")]
    hasta = request.query_params.get("hasta") or ps[-1]
    desde = request.query_params.get("desde") or max(month_add(hasta, -(meses - 1)), ps[0])
    lista, p = [], desde
    while p <= hasta and len(lista) < 36:
        lista.append(p)
        p = month_add(p, 1)
    return desde, hasta, lista, ps


def _atajos_meses(ps, base):
    """Botones de período iguales en todo el panel: los últimos meses por su nombre y rangos de 3 y 6 meses."""
    if not ps:
        return []
    out = [(TB.MESES_LARGO[int(p[5:7]) - 1], p, p) for p in reversed(ps[-3:])]
    for n in (3, 6):
        if len(ps) >= n:
            out.append((f"Últimos {n} meses", ps[-n], ps[-1]))
    return [(t, a, b, f"{base}?desde={a}&hasta={b}") for t, a, b in out]


@app.get("/login", response_class=HTMLResponse)
def login_get(request: Request):
    return page(request, "login.html", error=None)


@app.post("/login")
async def login_post(request: Request):
    f = await request.form()
    ip = request.headers.get("x-forwarded-for", request.client.host if request.client else "?").split(",")[0]
    n, t0 = _fails.get(ip, (0, 0))
    if n >= 5 and time.time() - t0 < 300:
        return page(request, "login.html", error="Demasiados intentos. Espera 5 minutos.")
    if check_password(db(), str(f.get("usuario", "")).strip().lower(), str(f.get("clave", ""))):
        _fails.pop(ip, None)
        request.session.update(user=str(f["usuario"]).strip().lower(), csrf=secrets.token_hex(16))
        return RedirectResponse("/", 303)
    _fails[ip] = (n + 1 if time.time() - t0 < 300 else 1, time.time())
    return page(request, "login.html", error="Usuario o clave incorrectos.")


@app.get("/logout")
def logout(request: Request):
    request.session.clear()
    return RedirectResponse("/login", 303)


@app.get("/", response_class=HTMLResponse)
def tablero(request: Request):
    user(request)
    con = db()
    u = con.execute("SELECT MAX(fecha) FROM venta_hora").fetchone()[0]
    if not u:
        return RedirectResponse("/cargar", 303)
    ultimo = date.fromisoformat(u)
    pre = TB.presets(ultimo)
    q = request.query_params
    clave = q.get("p") or ("" if q.get("desde") else "semana_pasada")
    try:
        if q.get("p"):
            nombre, d0, d1 = TB.periodo_clave(clave, pre)
        else:
            d0, d1 = date.fromisoformat(q["desde"]), date.fromisoformat(q["hasta"])
            if d1 < d0:
                d0, d1 = d1, d0
            d1 = min(d1, d0 + timedelta(days=730))
            nombre, clave = "Rango elegido", ""
    except (KeyError, ValueError):
        nombre, d0, d1 = pre["semana_pasada"]
        clave = "semana_pasada"
    cfg = F.load_cfg(con, d1.isoformat())
    cache = {}
    cmp = "anio" if q.get("cmp") == "anio" else "periodo"
    a0, a1 = TB.anterior(d0, d1, cmp)
    r, ra = TB.resultado(con, cfg, d0, d1, cache), TB.resultado(con, cfg, a0, a1, cache)
    n = (d1 - d0).days + 1
    dias = TB.agrupar(TB.ventas_diarias(con, cfg, d0, d1), n)
    dias_a = TB.agrupar(TB.ventas_diarias(con, cfg, a0, a1), n)
    sin_comparar = cmp == "anio" and not ra["neto"]
    var = lambda x, y: I.variacion(x, y) if y and not sin_comparar else None
    sem = TB.semanas(con, cfg, ultimo)
    sem_tarjetas = sem if d1 >= ultimo - timedelta(days=ultimo.weekday() + 1) else TB.semanas(con, cfg, min(d1, ultimo) + timedelta(days=7))
    sparks = {k: Markup(TB.spark([s[k] for s in sem_tarjetas])) for k in ("neto", "costo_venta", "margen", "sueldos_gastos", "ganancia", "tickets")}
    base_q = f"p={clave}" if clave else f"desde={d0}&hasta={d1}"
    meta_mes = None
    if d0.day == 1 and d0.month == d1.month and d0.year == d1.year and ((d1 + timedelta(days=1)).day == 1 or d1 >= ultimo):
        per_m = d0.strftime("%Y-%m")
        mv = MT.leer(con, per_m).get("venta")
        if mv:
            rit = MT.ritmo(con, F.load_cfg(con), per_m)
            real = rit["venta"] if rit else r["neto"]
            meta_mes = {"meta": mv, "real": real, "pct": round(100 * real / mv), "rit": rit, "per": per_m}
    datos = {"dias": dias, "dias_a": [x["neto"] for x in dias_a][:len(dias)],
             "cat": TB.por_categoria(con, cfg, d0, d1), "medios": TB.medios(con, d0, d1),
             "top": TB.top_productos(con, cfg, d0, d1), "semanas": sem,
             "cascada": [r["neto"], r["costo_venta"], r["sueldos"], r["gastos"], r["ganancia"]]}
    try:
        ahora = EC.ahora_datos(con) if FA._param(con, "fudo_oficial") else None
    except Exception:
        log.exception("bloque Ahora")
        ahora = None
    return page(request, "tablero.html", a=ahora, r=r, ra=ra, pre=pre, clave=clave, nombre=nombre, d0=d0, d1=d1, a0=a0, a1=a1,
                ultimo=ultimo, datos=json.dumps(datos, default=str), n=n,
                var={k: var(r[k], ra[k]) for k in ("neto", "costo_venta", "margen", "ganancia", "tickets", "ticket")},
                incompleto=d1 > ultimo, cmp=cmp, meta_mes=meta_mes, sin_comparar=sin_comparar, sparks=sparks, base_q=base_q,
                sem_desde=sem_tarjetas[0]["etiqueta"] if sem_tarjetas else "")


@app.get("/ahora", response_class=HTMLResponse)
def ahora_parcial(request: Request):
    """El bloque «Ahora» de Inicio, para refrescarlo sin recargar la página."""
    user(request)
    con = db()
    return T.TemplateResponse(request, "_ahora.html", {"a": EC.ahora_datos(con)})


@app.get("/mes", response_class=HTMLResponse)
def resumen(request: Request):
    user(request)
    con = db()
    cfg = F.load_cfg(con)
    ps = F.periodos(con)
    if not ps:
        return RedirectResponse("/cargar", 303)
    hoy = date.today().strftime("%Y-%m")
    cerrados = [x for x in ps if x < hoy] or ps
    per = request.query_params.get("periodo") or cerrados[-1]
    if per not in ps:
        per = cerrados[-1]
    parcial = per >= hoy
    p = F.pnl_mes(con, per, cfg)
    ctx = I.contexto(con, cfg, per, ps)
    v = I.veredicto(p, parcial)
    serie = [F.pnl_mes(con, x, cfg) for x in ps[-12:]]
    horas = F.ventas_por_hora(con, per)
    chart = {"labels": [f"{MESES[int(x['periodo'][5:7]) - 1]} {x['periodo'][2:4]}" for x in serie],
             "ventas": [x["ventas"]["neto"] for x in serie],
             "ganancia": [x["resultado_operacional"] if x["tiene_compras"] and x["periodo"] < hoy else None for x in serie],
             "horas": horas}
    pico = max(horas, key=lambda h: h["bruto"])["hora"] if horas else None
    dia = round(p["ventas"]["bruto"] / p["ventas"]["dias_abiertos"]) if p["ventas"]["dias_abiertos"] else 0
    eq = p["equilibrio"]["venta_bruta_dia"]
    kpi = {"var_venta": I.variacion(p["ventas"]["neto"], ctx["prev"]["ventas"]["neto"]) if ctx["prev"] else None,
           "var_anio": I.variacion(p["ventas"]["neto"], ctx["anio"]["ventas"]["neto"]) if ctx["anio"] else None,
           "insumos": I.por_mil(p, p["costo_venta"]), "ins_sue": I.por_mil(p, p["costo_venta"] + p["personal"]),
           "e_insumos": I.estado(I.por_mil(p, p["costo_venta"]), 350, 400, False),
           "e_ins_sue": I.estado(I.por_mil(p, p["costo_venta"] + p["personal"]), 600, 650, False),
           "dia": dia, "e_dia": ("ok" if dia >= eq else "bad") if eq else None,
           "dif_prom": p["resultado_operacional"] - ctx["prom_ganancia"] if ctx["prom_ganancia"] is not None else None}
    top = F.margen_productos(con, per, per, F.load_cfg(con, F.fin_de_mes(per)))
    i = ps.index(per)
    metas = MT.leer(con, per)
    rit = MT.ritmo(con, cfg, per, p)
    return page(request, "resumen.html", metas=metas, rit=rit, cmp_metas=MT.comparar(con, cfg, per, p, metas, rit),
                lista=MT.checklist(con, cfg, per, p) if not parcial else [], msg=request.session.pop("msg", None), p=p, per=per, ps=ps, v=v, des=I.desglose(p) if v["con_resultado"] else [],
                ctx=ctx, kpi=kpi, pend=I.pendientes(con, cfg, ps), chart=json.dumps(chart), pico=pico,
                medios=F.medios_pago(con, per), top=top, parcial=parcial,
                ant=ps[i - 1] if i > 0 else None, sig=ps[i + 1] if i < len(ps) - 1 else None)


@app.post("/metas")
async def metas_post(request: Request):
    f = await form(request)
    per = str(f.get("periodo", ""))[:7]
    num = lambda k: (lambda v: float(v) if v else None)(str(f.get(k, "")).replace(".", "").replace(",", ".").replace("$", "").replace("%", "").strip())
    try:
        vals = {"venta": num("venta"), "costo_venta_pct": num("costo_venta_pct"), "resultado": num("resultado")}
    except ValueError:
        request.session["msg"] = "No entendí uno de los números. Escríbelos sin letras, por ejemplo 4500000."
        return RedirectResponse(f"/mes?periodo={per}#metas", 303)
    MT.guardar(db(), per, vals, todos=f.get("alcance") == "todos")
    request.session["msg"] = "Metas guardadas."
    return RedirectResponse(f"/mes?periodo={per}#metas", 303)


@app.get("/resultados", response_class=HTMLResponse)
def resultados(request: Request):
    user(request)
    if request.query_params.get("vista") != "tabla":
        return estado_resultados(request)
    con = db()
    cfg = F.load_cfg(con)
    desde, hasta, lista, ps = rango(request, con)
    cols = [F.pnl_mes(con, x, cfg) for x in lista]
    grupos = [("costo_venta", "Costo de lo vendido", "costo_vendido"), ("personal", "Sueldos", "sueldos"),
              ("gasto_operacional", "Gastos del local", "gastos_local"),
              ("sin_clasificar", "Facturas sin categoría", "sin_categoria")]
    cats = {g: sorted({c for p in cols for c in p["lineas"].get(g, {})}) for g, _, _ in grupos}
    hoy = date.today().strftime("%Y-%m")
    for p in cols:
        p["completo"] = p["tiene_compras"] and p["periodo"] < hoy
    comp = [p for p in cols if p["completo"]]
    n = len(comp) or 1
    prom = {k: round(sum(p[k] for p in comp) / n) for k in
            ("costo_venta", "personal", "gasto_operacional", "sin_clasificar", "margen_bruto", "resultado_operacional")}
    prom.update(ventas=round(sum(p["ventas"]["neto"] for p in comp) / n), n=len(comp))
    return page(request, "resultados.html", cols=cols, grupos=grupos, lineas=cats, desde=desde, hasta=hasta, ps=ps,
                prom=prom, tasa=F.tasa_tarjetas(con, cfg))


def estado_resultados(request):
    con = db()
    cfg = F.load_cfg(con)
    ps = F.periodos(con)
    if not ps:
        return RedirectResponse("/cargar", 303)
    hoy = date.today().strftime("%Y-%m")
    con_compras = [x for x in ps if x < hoy and con.execute("SELECT 1 FROM compra WHERE fecha_doc >= ? AND fecha_doc < ? LIMIT 1",
                                                             F.mes_rango(x)).fetchone()]
    per = request.query_params.get("periodo") or (con_compras[-1] if con_compras else ps[-1])
    if per not in ps:
        per = ps[-1]
    est = E.estado(con, cfg, per, ps)
    desde_graf = con_compras[0] if con_compras else ps[0]
    serie = [F.pnl_mes(con, x, cfg) for x in ps[-12:] if x >= desde_graf]
    chart = {"labels": [f"{MESES[int(x['periodo'][5:7]) - 1]} {x['periodo'][2:4]}" for x in serie],
             "ventas": [x["ventas"]["neto"] for x in serie],
             "resultado": [x["resultado_operacional"] if x["tiene_compras"] and x["periodo"] < hoy else None for x in serie],
             "pct": [x["pct"]["resultado"] if x["tiene_compras"] and x["periodo"] < hoy else None for x in serie],
             "actual": [x["periodo"] == per for x in serie]}
    i = ps.index(per)
    det = E.detalle(con, cfg, per)
    det.update(E.detalle_costo(est["cur"]))
    c = est["cur"]
    fuera = 0      # los pagos sin boleta (Tupaj) ya están en sueldos
    fijos = c["personal"] + c["gasto_operacional"] - c["lineas"].get("gasto_operacional", {}).get("comision_tarjetas", 0)
    mc = 1 - (c["costo_venta"] + c["lineas"].get("gasto_operacional", {}).get("comision_tarjetas", 0)) / c["ventas"]["neto"] if c["ventas"]["neto"] else 0
    eq = {"fijos": fijos, "mc": round(100 * mc, 1), "fuera": fuera,
          "dia_fuera": round((fijos + fuera) / mc * (1 + cfg["empresa"]["iva"]) / c["equilibrio"]["dias_mes"]) if fuera and mc > 0 and c["equilibrio"]["dias_mes"] else None}
    return page(request, "estado.html", e=est, per=per, ps=ps, det=det, comp=E.composicion(est["cur"]),
                puente=E.puente(con, cfg, per, ps), compras=est["cur"]["compras"], eq=eq, caja=E.caja(con, cfg, per), desc=F.descuentos(con, per + "-01", per + "-31"),
                parcial=per >= hoy, ant=ps[i - 1] if i else None, sig=ps[i + 1] if i < len(ps) - 1 else None,
                anio_ant=E.menos(per, 12), chart=json.dumps(chart), colores=E.COLOR)


@app.get("/productos", response_class=HTMLResponse)
def productos(request: Request, v: str = ""):
    user(request)
    con = db()
    if v == "precios":
        desde, hasta = _ventana_precios(con)
        return page(request, "decisiones.html", vista="precios", desde=desde, hasta=hasta,
                    precios=A.precios_a_revisar(con, F.load_cfg(con), desde, hasta))
    if v == "combos":
        return page(request, "productos.html", vista="combos", of=O.resumen(con, F.load_cfg(con)))
    desde, hasta, _, ps = rango(request, con, 3)
    r = F.margen_productos(con, desde, hasta, F.load_cfg(con, F.fin_de_mes(hasta)))
    puntos = [{"x": d["cantidad"], "y": d["margen_unit"], "n": d["producto"], "c": d["contribucion"]}
              for d in r["productos"] if d["costo"] is not None]
    conteo = {g: sum(1 for d in r["productos"] if d["clase"] == g) for g in GRUPO_NOMBRE}
    conteo["sin"] = sum(1 for d in r["productos"] if d["costo"] is None)
    S.asegurar(con)
    segs = {x[0] for x in con.execute("SELECT DISTINCT producto FROM evento WHERE estado='activo' AND producto IS NOT NULL")}
    nuevos = [dict(x) for x in con.execute("SELECT * FROM producto_manual m WHERE NOT EXISTS "
                                           "(SELECT 1 FROM venta_producto v WHERE v.producto=m.producto) ORDER BY creado DESC")]
    cats_fudo = [x[0] for x in con.execute("SELECT DISTINCT categoria FROM venta_producto WHERE categoria IS NOT NULL ORDER BY 1")]
    return page(request, "productos.html", vista="", r=r, desde=desde, hasta=hasta, ps=ps, conteo=conteo, segs=segs,
                todos=todos_productos(con), nuevos=nuevos, cats_fudo=cats_fudo,
                grupo=request.query_params.get("grupo", ""), atajos=_atajos_meses(ps, "/productos"),
                chart=json.dumps({"puntos": puntos, "umbral": r["umbral"]}))


@app.post("/productos/costo")
async def producto_costo(request: Request):
    f = await form(request)
    con = db()
    prod, costo = str(f["producto"]), str(f.get("costo", "")).replace(".", "").strip()
    F.registrar_costo(con, prod, int(costo) if costo else None, "manual")
    con.commit()
    return RedirectResponse(volver(f, "/productos"), 303)


@app.get("/receta", response_class=HTMLResponse)
def receta(request: Request, p: str, r: str = "180", desde: str = "", hasta: str = ""):
    user(request)
    con = db()
    lineas = [dict(r) for r in con.execute(
        "SELECT i.id, i.nombre, i.unidad, r.cantidad, r.cantidad*i.precio_formato/i.cantidad_formato costo "
        "FROM receta r JOIN insumo i ON i.id=r.insumo_id WHERE r.producto=? ORDER BY costo DESC", (p,))]
    fijo = con.execute("SELECT * FROM producto_costo WHERE producto=?", (p,)).fetchone()
    ult = con.execute("SELECT MAX(fecha) FROM venta_producto WHERE producto=?", (p,)).fetchone()[0]
    venta = con.execute("SELECT SUM(bruto) b, SUM(cantidad) q FROM venta_producto WHERE producto=? AND fecha >= date(?, '-28 day')",
                        (p, ult or "2000-01-01")).fetchone()
    manual = con.execute("SELECT * FROM producto_manual WHERE producto=?", (p,)).fetchone()
    if not ult and not manual and not lineas and not fijo:
        raise HTTPException(404, "Ese producto no existe. Créalo desde Productos.")
    iva = F.load_cfg(con)["empresa"]["iva"]
    fudo = round(venta["b"] / venta["q"]) if venta["q"] else None
    precio_bruto = FA.precios_catalogo(con).get(p) or (manual["precio"] if manual and manual["precio"] else None) or fudo
    precio = round(precio_bruto / (1 + iva)) if precio_bruto else None
    total = F.costo_receta(con, p)
    costo = total if total is not None else (fijo["costo"] if fijo else None)
    vendidos = con.execute("SELECT SUM(cantidad) FROM venta_producto WHERE producto=? AND fecha >= date(?, '-89 day')",
                           (p, ult or "2000-01-01")).fetchone()[0]
    a, b, clave = RD.periodo(con, r, desde, hasta)
    rend = RD.producto(con, F.load_cfg(con), p, a, b) if ult else None
    return page(request, "receta.html", rend=rend, rd_desde=a, rd_hasta=b, rd_clave=clave, rangos=RD.RANGOS,
                rd_json=json.dumps(rend["grafico"]) if rend else "null",
                producto=p, lineas=lineas, total=total, fijo=fijo, costo=costo, iva=iva,
                precio=precio, precio_bruto=precio_bruto, precio_fudo=fudo, manual=manual, en_fudo=bool(ult),
                vendidos=round(vendidos or 0), todos=todos_productos(con), activo="/productos",
                insumos=[dict(r) for r in con.execute("SELECT * FROM insumo ORDER BY nombre")])


def todos_productos(con):
    return [r[0] for r in con.execute("SELECT producto FROM (SELECT DISTINCT producto FROM venta_producto UNION "
                                      "SELECT producto FROM producto_manual) WHERE producto <> '-' ORDER BY producto")]


@app.post("/producto")
async def producto_post(request: Request):
    """Crear un producto (antes de que exista en FUDO) o cambiar su precio de carta en el panel."""
    f = await form(request)
    con = db()
    nombre = " ".join(str(f.get("producto", "")).split())[:80]
    if not nombre:
        return RedirectResponse("/productos", 303)
    precio = str(f.get("precio", "")).replace(".", "").replace("$", "").strip()
    precio = int(precio) if precio.isdigit() else None
    act = con.execute("SELECT * FROM producto_manual WHERE producto=?", (nombre,)).fetchone()
    cat = str(f.get("categoria") or (act["categoria"] if act else "") or "").strip()[:60] or None
    con.execute("INSERT OR REPLACE INTO producto_manual VALUES (?,?,?,?)",
                (nombre, cat, precio, act["creado"] if act else date.today().isoformat()))
    con.commit()
    return RedirectResponse(f"/receta?p={quote(nombre)}", 303)


@app.post("/producto/unir")
async def producto_unir(request: Request):
    """Une un nombre duplicado con el producto que queda (el historial pasa al que queda)."""
    from . import alias as AL
    f = await form(request)
    con = db()
    viejo, nuevo = str(f.get("producto", "")), str(f.get("nuevo", ""))
    n = AL.unir(con, viejo, nuevo)
    request.session["msg"] = f"Listo: «{viejo}» ahora es parte de «{nuevo}» ({n} días de ventas pasaron)." if n else "No había nada que unir."
    return RedirectResponse(f"/receta?p={quote(nuevo or viejo)}", 303)


@app.post("/receta")
async def receta_post(request: Request):
    f = await form(request)
    con, prod = db(), str(f["producto"])
    if f.get("accion") == "nuevo_insumo":         # crea el insumo y lo agrega a la receta en un paso
        iid = con.execute("INSERT INTO insumo(nombre,unidad,cantidad_formato,precio_formato,actualizado) VALUES (?,?,?,?,?)",
                          (str(f["nombre"]).strip()[:60], str(f["unidad"]).strip()[:10] or "un",
                           float(str(f["formato"]).replace(",", ".")), int(str(f["precio"]).replace(".", "").replace("$", "")),
                           date.today().isoformat())).lastrowid
        F.registrar_insumo(con, iid)
        con.execute("INSERT OR REPLACE INTO receta VALUES (?,?,?)", (prod, iid, float(str(f["cantidad"]).replace(",", "."))))
        con.commit()
        return RedirectResponse(f"/receta?p={quote(prod)}", 303)
    if f.get("accion") == "quitar":
        con.execute("DELETE FROM receta WHERE producto=? AND insumo_id=?", (prod, int(f["insumo_id"])))
    else:
        con.execute("INSERT OR REPLACE INTO receta VALUES (?,?,?)",
                    (prod, int(f["insumo_id"]), float(str(f["cantidad"]).replace(",", "."))))
    con.commit()
    return RedirectResponse(f"/receta?p={quote(prod)}", 303)


@app.get("/insumos", response_class=HTMLResponse)
def insumos(request: Request):
    user(request)
    con = db()
    rows = [dict(r) for r in con.execute(
        "SELECT i.*, (SELECT COUNT(*) FROM receta r WHERE r.insumo_id=i.id) usos FROM insumo i ORDER BY nombre")]
    u = con.execute("SELECT MAX(fecha) FROM venta_producto").fetchone()[0] or date.today().isoformat()
    desde = (date.fromisoformat(u) - timedelta(days=89)).isoformat()
    uds = {r["producto"]: r["q"] / 3 for r in con.execute(
        "SELECT producto, SUM(cantidad) q FROM venta_producto WHERE fecha >= ? GROUP BY producto", (desde,))}
    origen = {}
    for v in con.execute("SELECT * FROM vinculo WHERE tipo='insumo'"):
        origen.setdefault(int(v["destino"]), set()).add(PV.nombre(con, v["rut"]))
    for i in rows:
        uso = sum(uds.get(r["producto"], 0) * r["cantidad"] for r in con.execute("SELECT * FROM receta WHERE insumo_id=?", (i["id"],)))
        i["gasto_mes"] = round(uso * i["precio_formato"] / i["cantidad_formato"])
        i["impacto10"] = round(i["gasto_mes"] * 0.10)
        i["origen"] = ", ".join(sorted(origen.get(i["id"], [])))
    return page(request, "insumos.html", rows=sorted(rows, key=lambda i: -i["gasto_mes"]))


@app.post("/insumos")
async def insumos_post(request: Request):
    f = await form(request)
    con = db()
    vals = (str(f["nombre"]).strip(), str(f["unidad"]).strip(), float(str(f["cantidad"]).replace(",", ".")),
            int(str(f["precio"]).replace(".", "")), date.today().isoformat())
    if f.get("id"):
        iid = int(f["id"])
        con.execute("UPDATE insumo SET nombre=?, unidad=?, cantidad_formato=?, precio_formato=?, actualizado=? WHERE id=?",
                    (*vals, iid))
    else:
        iid = con.execute("INSERT INTO insumo(nombre,unidad,cantidad_formato,precio_formato,actualizado) VALUES (?,?,?,?,?)",
                          vals).lastrowid
    F.registrar_insumo(con, iid)
    con.commit()
    return RedirectResponse("/insumos", 303)


@app.get("/compras", response_class=HTMLResponse)
def compras(request: Request):
    user(request)
    con = db()
    pers = [r[0] for r in con.execute("SELECT DISTINCT periodo FROM compra ORDER BY 1 DESC")]
    per = request.query_params.get("periodo") or (pers[0] if pers else "")
    rows = [dict(r) for r in con.execute(
        "SELECT c.*, COALESCE(c.categoria, p.categoria) cat FROM compra c LEFT JOIN proveedor p ON p.rut=c.rut "
        "WHERE c.periodo=? ORDER BY c.fecha_doc", (per,))]
    prov = PV.resumen(con)
    alias = {r["rut"]: r["alias"] for r in con.execute("SELECT * FROM proveedor_alias")}
    gastos = [dict(r) for r in con.execute("SELECT * FROM gasto_manual ORDER BY fecha DESC, id DESC LIMIT 60")]
    return page(request, "compras.html", rows=rows, prov=prov, per=per, pers=pers, gastos=gastos, alias=alias,
                movs=PV.movimientos(con))


@app.get("/proveedor", response_class=HTMLResponse)
def proveedor(request: Request, rut: str):
    user(request)
    con = db()
    info = con.execute("SELECT MAX(razon_social) razon, COUNT(*) n, MIN(fecha_doc) desde, MAX(fecha_doc) hasta, "
                       "SUM(CASE WHEN tipo_doc=61 THEN -neto ELSE neto END) neto FROM compra WHERE rut=?", (rut,)).fetchone()
    if not info["n"] and not con.execute("SELECT 1 FROM factura_linea WHERE rut=?", (rut,)).fetchone():
        raise HTTPException(404, "Proveedor no encontrado")
    cat = con.execute("SELECT categoria FROM proveedor WHERE rut=?", (rut,)).fetchone()
    alias = con.execute("SELECT alias FROM proveedor_alias WHERE rut=?", (rut,)).fetchone()
    prods = PV.productos(con, rut)
    facturas = [dict(r) for r in con.execute(
        "SELECT c.*, (SELECT COUNT(*) FROM factura_linea l WHERE l.tipo_doc=c.tipo_doc AND l.rut=c.rut AND l.folio=c.folio) lineas "
        "FROM compra c WHERE c.rut=? ORDER BY c.fecha_doc DESC LIMIT 12", (rut,))]
    for fa in facturas:
        fa["detalle"] = [dict(r) for r in con.execute(
            "SELECT COALESCE(texto, descripcion) d, cantidad, precio_neto, total_neto FROM factura_linea "
            "WHERE tipo_doc=? AND rut=? AND folio=? ORDER BY n", (fa["tipo_doc"], rut, fa["folio"]))]
    lista_p, lista_i = PV.destinos(con)
    hist = {"series": [{"n": x["texto"], "d": [{"x": h["fecha"], "y": h["precio"]} for h in x["historial"]]}
                       for x in sorted(prods, key=lambda x: -x["veces"])[:6] if len(x["historial"]) > 1],
            "meses": PV.compras_por_mes(con, rut)}
    return page(request, "proveedor.html", rut=rut, info=info, cat=cat["categoria"] if cat else None,
                alias=alias["alias"] if alias else "", nombre=PV.nombre(con, rut, info["razon"]), prods=prods,
                facturas=facturas, lista_p=lista_p, lista_i=lista_i, chart=json.dumps(hist), activo="/compras",
                hay_hist=bool(hist["series"]),
                msg=request.session.pop("msg", None))


@app.post("/proveedor/alias")
async def proveedor_alias(request: Request):
    f = await form(request)
    rut = str(f["rut"])
    PV.poner_alias(db(), rut, str(f.get("alias", "")))
    return RedirectResponse(f"/proveedor?rut={rut}", 303)


@app.post("/proveedor/vinculos")
async def proveedor_vinculos(request: Request):
    f = await form(request)
    con, rut, cambios, n = db(), str(f["rut"]), [], 0
    for clave in f.getlist("clave"):
        dest = str(f.get(f"d:{clave}", ""))
        div = str(f.get(f"x:{clave}", "1")).replace(",", ".").strip() or "1"
        try:
            div = float(div)
        except ValueError:
            div = 1.0
        tipo, _, destino = dest.partition(":")
        if dest == "nuevo:insumo":
            iid = PV.crear_insumo(con, rut, clave)
            if not iid:
                continue
            tipo, destino = "insumo", str(iid)
        actual = con.execute("SELECT tipo, destino, divisor FROM vinculo WHERE rut=? AND clave=?", (rut, clave)).fetchone()
        if actual and (actual["tipo"], actual["destino"], actual["divisor"]) == (tipo, destino, div):
            continue
        if not dest and not actual:
            continue
        cambios += PV.vincular(con, rut, clave, tipo, destino, div)
        n += 1
    request.session["msg"] = (f"Guardé {n} vínculo{'s' if n != 1 else ''}. Los costos de esos productos ya se toman de las facturas."
                              if n else "No había cambios que guardar.")
    return RedirectResponse(f"/proveedor?rut={rut}", 303)


@app.get("/stock", response_class=HTMLResponse)
def stock_page(request: Request, v: str = ""):
    user(request)
    con = db()
    cfg = F.load_cfg(con)
    filas = ST.estado(con, cfg)
    aj = [a for a in ST.ajustes(con, cfg) if abs(a["dif"]) >= 1 and not a["pendiente"]][:60]
    ult = con.execute("SELECT MAX(fecha) FROM stock_conteo").fetchone()[0]
    marcados = {p for p, a in VT.ajustes(con).items() if a.get("proveedor") == "SIN_FACTURA"}
    activos = {f["producto"] for f in filas if f["activo"]}
    sin_vinculo = [r[0] for r in con.execute(
        "SELECT DISTINCT s.producto FROM stock_conteo s WHERE NOT EXISTS (SELECT 1 FROM vinculo v WHERE v.tipo='producto' AND v.destino=s.producto) "
        "ORDER BY 1") if r[0] in activos and r[0] not in marcados]
    mes = date.today().strftime("%Y-%m")
    entradas = [dict(r) for r in con.execute("SELECT * FROM stock_entrada ORDER BY id DESC LIMIT 15")]
    pa, provs = VT.ajustes(con), PD.proveedores(con)
    ajuste = [{"producto": p, "vida": VT.vida(con, p, pa), "objetivo": (pa.get(p) or {}).get("objetivo"),
               "proveedor": (pa.get(p) or {}).get("proveedor") or ""} for p in ST.productos(con)
              if p in activos or (pa.get(p) and any((pa[p] or {}).get(k) for k in ("objetivo", "proveedor")))]
    pedidos = PD.sugerido(con, cfg)
    try:
        from .alias import mapa as _mapa
        _al = _mapa(con)
        fudo_st = {_al.get(k, k): x for k, x in FA.stock_fudo(con).items()}
    except Exception:
        fudo_st = {}
    return page(request, "stock.html", fudo_st=fudo_st, v=v if v in ("vitrina", "pedidos") else "", vitrina=sorted(VT.estado(con, con_hoy=True), key=lambda x: (x["dias"], x["producto"])), pedidos=pedidos,
                ajuste=ajuste, provs=provs, dias_prov=[(g["rut"], g["nombre"], g["dias"], g["minimo"]) for g in pedidos if g["rut"] and g["rut"] != "SIN_FACTURA"],
                mensaje_pedido=PD.mensaje, sug=ST.sugerencias(con), entradas=entradas, prods=[p for p in ST.productos(con) if p in activos] or ST.productos(con),
                hoy=date.today().isoformat(), msg=request.session.pop("msg", None), filas=filas, ajustes=aj, ultimo=ult, sin_vinculo=sin_vinculo,
                valor=sum(f["valor"] or 0 for f in filas), merma=ST.merma_mes(con, mes, cfg), mes=mes, falta_ventas=ST.falta_ventas(con),
                ventas_hasta=ST.ventas_hasta(con),
                dias=(date.today() - date.fromisoformat(ult)).days if ult else None)


@app.post("/stock")
async def stock_post(request: Request):
    f = await form(request)
    con = db()
    acc = f.get("accion")
    if acc == "llegada":
        try:
            n = float(str(f.get("cantidad", "")).replace(",", "."))
        except ValueError:
            n = 0
        prod = str(f.get("producto", ""))
        if n > 0 and prod in ST.productos(con):
            ST.registrar_llegada(con, prod, n, str(f.get("fecha") or date.today().isoformat())[:10],
                                 str(f.get("nota", "")).strip()[:120] or None, "panel")
            request.session["msg"] = f"Anoté que llegaron {n:g} {prod}."
    elif acc == "borrar_llegada":
        con.execute("DELETE FROM stock_entrada WHERE id=?", (int(f["id"]),))
        con.commit()
    elif acc == "ajustes":
        def num(k):
            try:
                return float(str(f.get(k, "")).replace(",", ".")) if str(f.get(k, "")).strip() else None
            except ValueError:
                return None
        aj = VT.ajustes(con)
        for p in ST.productos(con):       # solo cambia lo que trae el formulario (cada pestaña manda sus campos)
            a = aj.get(p) or {}
            vida, obj, prov = a.get("vida"), a.get("objetivo"), a.get("proveedor")
            if f"vida:{p}" in f:
                d = num(f"vida:{p}")
                vida = int(d) if d and d > 0 else None
            if f"obj:{p}" in f:
                o = num(f"obj:{p}")
                obj = o if o is not None and o >= 0 else None
            if f"prov:{p}" in f:
                prov = str(f.get(f"prov:{p}", "")).strip() or None
            VT.guardar_ajuste(con, p, vida, obj, prov)
        for k in f.keys():
            if str(k).startswith("dias:"):
                d = num(k)
                if d and d > 0:
                    PD.guardar_dias(con, str(k)[5:], d)
            if str(k).startswith("min:"):
                d = num(str(k))
                if d is not None and d >= 0:
                    PD.guardar_minimo(con, str(k)[4:], d)
        request.session["msg"] = "Ajustes guardados."
    elif acc == "sin_factura":
        aj = VT.ajustes(con)
        for p in f.getlist("p"):
            a = aj.get(p) or {}
            VT.guardar_ajuste(con, p, a.get("vida"), a.get("objetivo"), "SIN_FACTURA")
        request.session["msg"] = "Listo: esos productos se anotan al llegar y salen del aviso."
    elif acc == "vincular":
        for v in f.getlist("v"):
            rut, _, resto = str(v).partition("|")
            clave, _, prod = resto.partition("|")
            if rut and clave and prod:
                PV.vincular(con, rut, clave, "producto", prod, 1)
        request.session["msg"] = "Vínculos guardados: los pedidos de esos productos ya se suman solos al stock."
    v = str(f.get("v", ""))
    return RedirectResponse("/stock" + (f"?v={v}" if v in ("vitrina", "pedidos") else ""), 303)


@app.get("/seguimiento", response_class=HTMLResponse)
def seguimiento(request: Request):
    user(request)
    con = db()
    cfg = F.load_cfg(con)
    S.asegurar(con)
    tipo = request.query_params.get("tipo") or None
    prod = request.query_params.get("producto") or None
    grupos = S.lista(con, cfg, tipo if tipo in S.TIPOS else None, prod)
    if not prod:                                   # lo que tiene pocos datos va al final, plegado
        grupos = [g for g in grupos if not g["debil"]] + [g for g in grupos if g["debil"]]
    n_debiles = 0 if prod else sum(1 for g in grupos if g["debil"])
    conteo = {t: con.execute("SELECT COUNT(*) FROM evento WHERE estado='activo' AND tipo=?", (t,)).fetchone()[0] for t in S.TIPOS}
    prods = [r[0] for r in con.execute("SELECT DISTINCT producto FROM venta_producto ORDER BY producto")]
    return page(request, "seguimiento.html", n_debiles=n_debiles, n_fuertes=len(grupos) - n_debiles, grupos=grupos, tipo=tipo, producto=prod, conteo=conteo, tipos=S.TIPOS,
                prods=prods, hoy=date.today().isoformat(), chart=json.dumps([g["semanas"] for g in grupos]))


@app.post("/seguimiento")
async def seguimiento_post(request: Request):
    f = await form(request)
    con = db()
    acc = f.get("accion")
    if acc == "nueva":
        titulo = str(f.get("titulo", "")).strip()[:140]
        fecha = str(f.get("fecha") or date.today().isoformat())[:10]
        if titulo:
            S.crear(con, fecha, "decision", str(f.get("producto") or "") or None, titulo, {}, "manual",
                    str(f.get("nota", "")).strip()[:500] or None)
    elif acc in ("ocultar", "nota"):
        ids = [int(x) for x in str(f.get("ids", "")).split(",") if x.isdigit()]
        for i in ids:
            if acc == "ocultar":
                con.execute("UPDATE evento SET estado='oculto' WHERE id=?", (i,))
            else:
                con.execute("UPDATE evento SET nota=? WHERE id=?", (str(f.get("nota", "")).strip()[:500] or None, i))
    con.commit()
    return RedirectResponse(volver(f, "/seguimiento"), 303)


@app.post("/compras/proveedor")
async def compras_proveedor(request: Request):
    f = await form(request)
    con, cat = db(), str(f.get("categoria", ""))
    if cat in F.CATEGORIAS:
        con.execute("INSERT INTO proveedor(rut, nombre, categoria) VALUES (?,?,?) "
                    "ON CONFLICT(rut) DO UPDATE SET categoria=excluded.categoria", (str(f["rut"]), str(f.get("nombre", "")), cat))
    else:
        con.execute("DELETE FROM proveedor WHERE rut=?", (str(f["rut"]),))
    con.commit()
    return RedirectResponse(volver(f, "/compras"), 303)


@app.get("/turnos", response_class=HTMLResponse)
def turnos_page(request: Request):
    user(request)
    con = db()
    ultimo = con.execute("SELECT MAX(fecha) FROM venta_hora").fetchone()[0]
    if not ultimo:
        return RedirectResponse("/cargar", 303)
    ultimo = date.fromisoformat(ultimo)
    q = request.query_params
    pres = TB.presets(ultimo)
    clave = q.get("p") or ("" if q.get("desde") or q.get("mes") else f"m{ultimo.strftime('%Y-%m')}")
    mes = q.get("mes", "")
    try:
        nombre, d0, d1 = TB.periodo_clave(clave, pres) if clave else (None, None, None)
    except KeyError:
        nombre = None
    if nombre:
        pass
    elif len(mes) == 7 and mes in F.periodos(con):
        d0, d1 = date.fromisoformat(mes + "-01"), date.fromisoformat(F.fin_de_mes(mes))
        nombre = I.mes_largo(mes).capitalize()
    else:
        try:
            d0, d1 = date.fromisoformat(q.get("desde", "")), date.fromisoformat(q.get("hasta", ""))
        except ValueError:
            clave = f"m{ultimo.strftime('%Y-%m')}"
            nombre, d0, d1 = TB.periodo_clave(clave, pres)
        else:
            d0, d1 = min(d0, d1), max(d0, d1)
            nombre = "Rango elegido"
    d1 = min(d1, ultimo)
    cfg = F.load_cfg(con, d1.isoformat())
    tur = GS.analisis_turnos(con, d0, d1)
    GS.costos_personas(con, cfg, tur, cfg["empresa"]["iva"])
    horas = {d: GS.horas_por_turno(con, d, d0, d1) for d in range(6)}
    return page(request, "turnos.html", tur=tur, dias=GS.DIAS, graf=json.dumps({"horas": horas}), msg=request.session.pop("msg", None),
                presets=[(k, v[0]) for k, v in pres.items() if k != "anio"],
                clave=clave, nombre=nombre, d0=d0, d1=d1, ultimo=ultimo, meses=list(reversed(F.periodos(con))), mes=mes,
                hp=EC.horas_producto(con, d0.isoformat(), d1.isoformat()))


@app.get("/costos-fijos", response_class=HTMLResponse)
def costos_fijos(request: Request, plantilla: str = "costos_fijos.html"):
    user(request)
    if plantilla not in ("costos_fijos.html", "turnos.html"):
        plantilla = "costos_fijos.html"
    con = db()
    cfg = F.load_cfg(con)
    ps0 = F.periodos(con)
    serv = [x for x in GS.servicios_mes(con, 8) if not ps0 or x["periodo"] >= ps0[0]]
    return page(request, plantilla, serv=serv, esp=GS.esperado(con),
                graf=json.dumps({"serv": serv}), msg=request.session.pop("msg", None),
                rows=[dict(r) for r in con.execute("SELECT * FROM costo_fijo ORDER BY categoria, nombre")],
                ppm=cfg["empresa"]["ppm_tasa"] * 100, emp=cfg["empresa"],
                calc=F.tasa_tarjetas(con, dict(cfg, empresa=dict(cfg["empresa"], comision_debito=None, comision_credito=None))))


@app.post("/turnos")
async def turnos_post(request: Request):
    f = await form(request)
    con = db()
    acc = f.get("accion")
    if acc == "borrar":
        con.execute("DELETE FROM turno WHERE id=?", (int(f["id"]),))
    elif acc == "agregar":
        import re as _re
        desde, hasta = str(f.get("desde", "")), str(f.get("hasta", ""))
        if not (_re.fullmatch(r"\d{2}:\d{2}", desde) and _re.fullmatch(r"\d{2}:\d{2}", hasta)) or desde >= hasta:
            request.session["msg"] = "Revisa las horas del turno (formato 09:00 y que termine después de empezar)."
            return RedirectResponse("/turnos", 303)
        dias = [int(d) for d in f.getlist("dia") if str(d).isdigit() and 0 <= int(d) <= 6]
        for d in dias:
            con.execute("INSERT INTO turno(persona,dia,desde,hasta,en_resultado) VALUES (?,?,?,?,?)",
                        (str(f["persona"]).strip()[:30], d, desde, hasta, 1 if f.get("en_resultado") else 0))
    elif acc == "pago":
        v = str(f.get("pago", "")).replace(".", "").replace("$", "").strip()
        clave = "pago_" + str(f["persona"]).strip()[:30]
        if v.isdigit():
            con.execute("INSERT OR REPLACE INTO parametro VALUES (?,?)", (clave, v))
        else:
            con.execute("DELETE FROM parametro WHERE clave=?", (clave,))
        from .web_util import sincronizar_pagos
        sincronizar_pagos(con)      # su pago es un gasto fijo del estado de resultados
    elif acc == "esperado":
        for k in ("luz", "agua"):
            v = str(f.get(k, "")).replace(".", "").replace("$", "").strip()
            if v.isdigit():
                con.execute("INSERT OR REPLACE INTO parametro VALUES (?,?)", (f"esperado_{k}", v))
    con.commit()
    return RedirectResponse("/costos-fijos#cuentas" if acc == "esperado" else "/turnos", 303)


@app.post("/costos-fijos")
async def costos_fijos_post(request: Request):
    f = await form(request)
    con = db()
    if f.get("accion") == "ppm":
        con.execute("INSERT OR REPLACE INTO parametro VALUES ('ppm_tasa', ?)",
                    (str(float(str(f["ppm"]).replace(",", ".")) / 100),))
    elif f.get("accion") == "tarjetas":
        for k in ("comision_debito", "comision_credito"):
            v = str(f.get(k, "")).replace(",", ".").strip()
            con.execute("INSERT OR REPLACE INTO parametro VALUES (?, ?)", (k, str(float(v)) if v else ""))
    elif f.get("accion") == "borrar":
        con.execute("DELETE FROM costo_fijo WHERE id=?", (int(f["id"]),))
    else:
        vals = (str(f["nombre"]).strip(), str(f["categoria"]), int(str(f["monto"]).replace(".", "")),
                str(f["desde"]), str(f.get("hasta") or "") or None, 1 if f.get("estimado") else 0)
        if vals[1] not in F.CATEGORIAS:
            raise HTTPException(400, "Categoría inválida")
        if f.get("id"):
            con.execute("UPDATE costo_fijo SET nombre=?, categoria=?, monto=?, desde=?, hasta=?, estimado=? WHERE id=?", (*vals, int(f["id"])))
        else:
            con.execute("INSERT INTO costo_fijo(nombre,categoria,monto,desde,hasta,estimado) VALUES (?,?,?,?,?,?)", vals)
    con.commit()
    return RedirectResponse("/costos-fijos", 303)


@app.get("/impuestos", response_class=HTMLResponse)
def impuestos(request: Request):
    user(request)
    con = db()
    cfg = F.load_cfg(con)
    _, _, lista, _ = rango(request, con, 12)
    rows = [{"periodo": x, **F.iva_mes(con, x, cfg),
             "tiene_compras": bool(con.execute("SELECT 1 FROM compra WHERE periodo=? LIMIT 1", (x,)).fetchone())}
            for x in reversed(lista)]
    return page(request, "impuestos.html", rows=rows, ppm=cfg["empresa"]["ppm_tasa"] * 100, ap=IVA.apartar(con, cfg),
                cuadre=IVA.cuadre(con, cfg), perdido=IVA.perdido(con), msg=request.session.pop("msg", None))


@app.post("/f29")
async def f29_post(request: Request):
    f = await form(request)
    con = db()
    if f.get("accion") == "tasa":
        con.execute("INSERT OR REPLACE INTO parametro VALUES ('ppm_tasa', ?)", (str(float(str(f["tasa"]).replace(",", ".")) / 100),))
        con.commit()
        request.session["msg"] = "Tasa de PPM actualizada."
        return RedirectResponse("/impuestos", 303)
    num = lambda k: int(str(f.get(k) or "0").replace(".", "").replace("$", "").strip() or 0)
    try:
        IVA.guardar_f29(con, {"periodo": str(f.get("periodo", "")), "debito": num("debito"), "credito": num("credito"),
                              "ppm": num("ppm"), "total": num("total"), "ventas_neto": num("ventas_neto") or None})
        request.session["msg"] = "F29 guardado."
    except ValueError as e:
        request.session["msg"] = str(e)
    return RedirectResponse("/impuestos", 303)


@app.get("/decisiones")
def decisiones_vieja(v: str = ""):
    return RedirectResponse("/ventas" if v == "tendencias" else "/ventas?v=ideas", 303)


def _ventana_precios(con):
    ps = F.periodos(con)
    hoy = date.today().strftime("%Y-%m")
    cerrados = [x for x in ps if x < hoy] or ps
    return cerrados[max(len(cerrados) - 3, 0)], cerrados[-1]


@app.get("/ventas", response_class=HTMLResponse)
def ventas(request: Request, v: str = ""):
    """Ventas → Por día y hora (estimación de la semana, días, mapa de horas, productos que suben o bajan)
    e Ideas para vender más (recomendaciones y combos para probar)."""
    user(request)
    con = db()
    cfg = F.load_cfg(con)
    if not F.periodos(con):
        return RedirectResponse("/cargar", 303)
    dias, mapa, tend = A.por_dia_semana(con), A.mapa_horas(con), A.tendencia_productos(con)
    if v == "ideas":
        desde, hasta = _ventana_precios(con)
        precios = A.precios_a_revisar(con, cfg, desde, hasta)
        return page(request, "decisiones.html", vista="ideas", rec=A.recomendaciones(dias, mapa, precios, tend),
                    of=O.resumen(con, cfg), ini=A.ventanas(con)[0])
    return page(request, "decisiones.html", vista="ventas", dias=dias, mapa=mapa, est=A.estimacion(con), tend=tend,
                ini=A.ventanas(con)[0])


@app.get("/simulador", response_class=HTMLResponse)
def simulador(request: Request):
    user(request)
    con = db()
    cfg = F.load_cfg(con)
    sim = SIM.base(con, cfg)
    if sim:
        sim["elasticidad"] = SIM.elasticidad(con, cfg)
    return page(request, "decisiones.html", vista="simulador", sim=sim, sim_json=json.dumps(sim, default=str))


@app.get("/bot", response_class=HTMLResponse)
def bot_pagina(request: Request):
    u = user(request)
    con = db()
    mes = date.today().strftime("%Y-%m")
    uso = con.execute("SELECT COUNT(*) n, COALESCE(SUM(entrada),0) e, COALESCE(SUM(salida),0) s FROM api_uso "
                      "WHERE fecha >= ?", (mes + "-01",)).fetchone()
    caps = [dict(r) | {"d": json.loads(r["datos"])} for r in con.execute(
        "SELECT * FROM captura ORDER BY id DESC LIMIT 25")]
    from . import claves
    est = claves.estado()
    return page(request, "bot.html", codigo=request.session.pop("codigo", None), uso=dict(uso),
                chats=[dict(r) for r in con.execute("SELECT * FROM telegram_chat ORDER BY creado")], caps=caps,
                bot_nombre=est["nombre"], claves=est, msgs=request.session.pop("msgs", []))


@app.post("/bot")
async def bot_post(request: Request):
    f = await form(request)
    con = db()
    if f.get("accion") == "codigo":
        from .bot import nuevo_codigo
        request.session["codigo"] = nuevo_codigo(con, request.session["user"])
    elif f.get("accion") == "claves":
        from . import claves
        token, clave = str(f.get("token", "")).strip(), str(f.get("clave", "")).strip()
        token_as = str(f.get("token_asesor", "")).strip()
        try:
            if not token and not clave and not token_as:
                raise ValueError("No pegaste ninguna clave.")
            claves.guardar(token or None, clave or None, token_asesor=token_as or None)
            request.session["msgs"] = [("ok", "Claves guardadas y probadas. El bot se conecta en menos de un minuto.")]
        except (ValueError, OSError) as e:
            request.session["msgs"] = [("bad", str(e))]
        except Exception:
            request.session["msgs"] = [("bad", "No pude comprobar las claves: el servidor no logró conectarse. Intenta de nuevo.")]
    elif f.get("accion") == "desvincular":
        con.execute("DELETE FROM telegram_chat WHERE chat_id=?", (int(f["chat_id"]),))
        con.commit()
    return RedirectResponse("/bot", 303)


@app.post("/gastos/borrar")
async def gasto_borrar(request: Request):
    f = await form(request)
    con = db()
    con.execute("DELETE FROM gasto_manual WHERE id=?", (int(f["id"]),))
    con.commit()
    return RedirectResponse("/compras", 303)


@app.get("/clave", response_class=HTMLResponse)
def clave_page(request: Request):
    user(request)
    usuarios = [r[0] for r in db().execute("SELECT nombre FROM usuario ORDER BY nombre")]
    return page(request, "clave.html", usuarios=usuarios, msg=request.session.pop("msg", None), error=request.session.pop("error", None))


@app.post("/clave")
async def clave_post(request: Request):
    """Con la sesión abierta se puede poner una clave nueva (la propia o la de otro usuario del panel), sin la anterior."""
    f = await form(request)
    from .auth import set_password
    con = db()
    nombre = str(f.get("usuario", "")).strip().lower()
    a, b = str(f.get("clave", "")), str(f.get("repetir", ""))
    existe = con.execute("SELECT 1 FROM usuario WHERE nombre=?", (nombre,)).fetchone()
    if not existe:
        request.session["error"] = "Ese usuario no existe."
    elif len(a) < 10:
        request.session["error"] = "La clave debe tener al menos 10 caracteres."
    elif a != b:
        request.session["error"] = "Las dos claves no son iguales."
    else:
        set_password(con, nombre, a)
        log.info("clave cambiada para %s por %s", nombre, request.session.get("user"))
        request.session["msg"] = f"Listo: la clave de «{nombre}» quedó cambiada."
    return RedirectResponse("/clave", 303)


@app.get("/ayuda", response_class=HTMLResponse)
def ayuda(request: Request):
    user(request)
    con = db()
    from . import ayuda as AY
    return page(request, "ayuda.html", rutina=AY.rutina(con), ej=AY.ejemplos(con))


@app.get("/cargar", response_class=HTMLResponse)
def cargar(request: Request):
    user(request)
    con = db()
    hace = (date.today() - timedelta(days=7)).isoformat()
    trabajos = [dict(r) for r in con.execute("SELECT * FROM trabajo WHERE total > 0 AND (estado='en curso' OR creado >= ?) "
                                             "ORDER BY id DESC LIMIT 3", (hace,))]
    estado = {"ventas": con.execute("SELECT MIN(fecha), MAX(fecha) FROM venta_hora").fetchone(),
              "productos": con.execute("SELECT MIN(fecha), MAX(fecha) FROM venta_producto").fetchone(),
              "compras": [r[0] for r in con.execute("SELECT DISTINCT periodo FROM compra ORDER BY 1")],
              "lineas": con.execute("SELECT COUNT(*) FROM factura_linea").fetchone()[0]}
    return page(request, "cargar.html", estado=estado, msgs=request.session.pop("msgs", []), trabajos=trabajos,
                pendiente=_pendiente(request.session.get("pendiente")), cal=CG.calendario(con), archivos=CG.archivos(con),
                en_curso=any(t["estado"] == "en curso" for t in trabajos))


PENDIENTES = Path(DB_PATH).parent / "pendientes"


def _post_importacion(con, tipos, msgs):
    if "productos" in tipos:
        n = S.detectar(con, avisar_desde=(date.today() - timedelta(days=30)).isoformat())
        if n:
            msgs.append(("ok", f"Detecté {len(n)} cambios nuevos en la carta (precios o productos). Míralos en Productos → Historial de cambios."))


@app.post("/cargar")
async def cargar_post(request: Request):
    """PDF y ZIP se leen en segundo plano. Los Excel de FUDO y el CSV del SII quedan en espera con una vista previa
    de lo que van a cambiar, y se guardan al confirmar."""
    f = await form(request)
    con, msgs, lote, previas = db(), [], [], []
    token = secrets.token_hex(8)
    carpeta = PENDIENTES / token
    for up in f.getlist("archivos"):
        name = Path(getattr(up, "filename", "") or "").name
        if not name:
            continue
        data = await up.read()
        low = name.lower()
        try:
            if len(data) > (80 if low.endswith(".zip") else 20) * 1024 * 1024:
                raise ValueError("archivo demasiado grande (máximo 20 MB, o 80 MB si es ZIP)")
            if low.endswith(".zip"):
                # FUDO exporta el stock como ZIP con un Excel adentro: los Excel/CSV van a la vista previa, los PDF al lector de facturas
                import zipfile, io
                with zipfile.ZipFile(io.BytesIO(data)) as z:
                    pdfs = False
                    for i in z.infolist():
                        base = i.filename.rsplit("/", 1)[-1]
                        if base.startswith(".") or i.is_dir():
                            continue
                        if base.lower().endswith((".xlsx", ".csv")) and i.file_size < 20 * 1024 * 1024:
                            carpeta.mkdir(parents=True, exist_ok=True)
                            (carpeta / base).write_bytes(z.read(i))
                            previas.append(CG.vista_previa(con, base, str(carpeta / base)))
                        elif base.lower().endswith(".pdf"):
                            pdfs = True
                    if pdfs:
                        lote.append((name, data))
                    elif not any(True for i in z.infolist() if i.filename.lower().endswith((".xlsx", ".csv"))):
                        raise ValueError("el ZIP no trae ni Excel ni PDF")
            elif low.endswith(".pdf"):
                lote.append((name, data))
            elif low.endswith(".toml"):
                F.seed_from_config(con, tomllib.loads(data.decode("utf-8")))
                msgs.append(("ok", f"{name}: configuración inicial cargada"))
            else:
                carpeta.mkdir(parents=True, exist_ok=True)
                ruta = carpeta / name
                ruta.write_bytes(data)
                previas.append(CG.vista_previa(con, name, str(ruta)))
        except Exception as e:  # se informa al usuario archivo por archivo
            msgs.append(("bad", f"{name}: {e}"))
    if lote:
        if not os.environ.get("ANTHROPIC_API_KEY") and not __import__("lazzy.claves", fromlist=["leer"]).leer().get("ANTHROPIC_API_KEY"):
            msgs.append(("bad", "Para leer facturas en PDF falta la clave de Anthropic (página Bot de Telegram)."))
        else:
            H.lanzar(DB_PATH, lote)
            msgs.append(("ok", "Estoy leyendo las facturas en segundo plano. El avance aparece aquí abajo; puedes seguir usando el panel."))
    if previas:          # la vista previa queda junto a los archivos; la sesión solo guarda el código
        (carpeta / "previa.json").write_text(json.dumps(previas, ensure_ascii=False))
        request.session["pendiente"] = token
    request.session["msgs"] = msgs
    return RedirectResponse("/cargar", 303)


def _pendiente(token):
    if not token or not isinstance(token, str) or not token.isalnum():
        return None
    f = PENDIENTES / token / "previa.json"
    return {"token": token, "previas": json.loads(f.read_text())} if f.exists() else None


@app.post("/cargar/confirmar")
async def cargar_confirmar(request: Request):
    f = await form(request)
    pend = _pendiente(request.session.pop("pendiente", None))
    con, msgs, tipos = db(), [], set()
    if pend and f.get("accion") == "guardar" and str(f.get("token")) == pend["token"]:
        carpeta = PENDIENTES / pend["token"]
        for x in pend["previas"]:
            ruta = carpeta / x["nombre"]
            try:
                t, m = CG.importar(con, x["nombre"], str(ruta))
                tipos.add(t)
                msgs.append(("ok", m))
            except Exception as e:
                msgs.append(("bad", f"{x['nombre']}: {e}"))
        _post_importacion(con, tipos, msgs)
    elif pend:
        msgs.append(("ok", "No se guardó nada."))
    if pend:
        import shutil
        shutil.rmtree(PENDIENTES / pend["token"], ignore_errors=True)
    request.session["msgs"] = msgs
    return RedirectResponse("/cargar", 303)


@app.get("/calendario", response_class=HTMLResponse)
def calendario_page(request: Request):
    user(request)
    con = db()
    hoy = date.today()
    if not con.execute("SELECT 1 FROM calendario WHERE origen='auto' LIMIT 1").fetchone():
        K.sembrar(con, hoy)
    cl = K.clima(con, hoy - timedelta(days=120), hoy + timedelta(days=7))
    prox = K.eventos(con, hoy, hoy + timedelta(days=90))
    por_dia = {}
    for e in prox:
        por_dia.setdefault(e["fecha"], []).append(e)
    semana = [{"fecha": hoy + timedelta(days=i), "iso": (hoy + timedelta(days=i)).isoformat(),
               "clima": cl.get((hoy + timedelta(days=i)).isoformat()), "ev": por_dia.get((hoy + timedelta(days=i)).isoformat(), [])}
              for i in range(7)]
    # eventos de un día ya pasados, agrupados por fecha (Halloween y un feriado el mismo día cuentan una vez)
    grupos = {}
    for e in K.eventos(con, hoy - timedelta(days=365), hoy - timedelta(days=1)):
        if not e["hasta"] or e["hasta"] == e["fecha"]:
            grupos.setdefault(e["fecha"], []).append(e)
    pas = []
    for f, es in grupos.items():
        medir = next((e["medir"] for e in es if e.get("medir")), None)
        ef = K.efecto(con, f, medir)
        if ef and ef["dif_pct"] is not None:
            pas.append({"fecha": f, "nombres": [e["nombre"] for e in es], "ef": ef, "clima": cl.get(f)})
    pas.sort(key=lambda x: -x["ef"]["dif_pct"])
    tope = max([abs(x["ef"]["dif_pct"]) for x in pas] + [1])
    lluvia = [(f, c, K.efecto(con, f)) for f, c in sorted(cl.items(), reverse=True) if f < hoy.isoformat() and (c.get("lluvia") or 0) >= 1][:12]
    act = (con.execute("SELECT valor FROM parametro WHERE clave='contexto_actualizado'").fetchone() or [None])[0]
    return page(request, "calendario.html", prox=prox, pas=pas, tope=tope, semana=semana, cl=cl, lluvia=lluvia, act=act,
                tipos=K.TIPOS, dias=K.DIAS, meses=K.MESES, hoy=hoy.isoformat(), msg=request.session.pop("msg", None))


@app.post("/calendario")
async def calendario_post(request: Request):
    f = await form(request)
    con = db()
    acc = f.get("accion")
    if acc == "borrar":
        con.execute("DELETE FROM calendario WHERE id=?", (int(f["id"]),))
        con.commit()
    elif acc == "actualizar":
        r = K.actualizar(con, forzar=True)
        request.session["msg"] = (f"Listo: {r['clima']} días de clima y {r['feriados']} feriados nuevos."
                                  + (" No se pudo: " + "; ".join(r["errores"]) if r["errores"] else ""))
    else:
        fecha, nombre = str(f.get("fecha") or ""), str(f.get("nombre") or "").strip()
        if fecha and nombre:
            K.agregar(con, fecha, nombre, str(f.get("tipo") or "propio"), hasta=str(f.get("hasta") or "") or None,
                      nota=str(f.get("nota") or "").strip() or None, medir=str(f.get("medir") or "").strip() or None)
            con.commit()
    return RedirectResponse("/calendario", 303)


@app.get("/bitacora", response_class=HTMLResponse)
def bitacora_page(request: Request, f: str = ""):
    user(request)
    con = db()
    rows = K.decisiones(con)
    revisar = {d["id"] for d in K.por_revisar(con)}
    filtros = {"abiertas": lambda d: d["estado"] in ("propuesta", "decidida"), "revisar": lambda d: d["id"] in revisar,
               "cerradas": lambda d: d["estado"] in ("hecha", "funcionó", "no funcionó", "revertida")}
    cuenta = {k: sum(1 for d in rows if fn(d)) for k, fn in filtros.items()}
    if f in filtros:
        rows = [d for d in rows if filtros[f](d)]
    return page(request, "bitacora.html", rows=rows, revisar=revisar, hoy=date.today().isoformat(), f=f, cuenta=cuenta,
                total=sum(cuenta[k] for k in ("abiertas", "cerradas")) or len(rows), meses=K.MESES)


@app.post("/bitacora")
async def bitacora_post(request: Request):
    f = await form(request)
    con = db()
    g = lambda k: (str(f.get(k) or "").strip() or None)
    if f.get("accion") == "borrar":
        con.execute("DELETE FROM decision WHERE id=?", (int(f["id"]),))
    elif f.get("id"):
        con.execute("UPDATE decision SET fecha=?, que=?, por_que=?, esperado=?, revisar=?, resultado=?, estado=? WHERE id=?",
                    (g("fecha"), g("que"), g("por_que"), g("esperado"), g("revisar"), g("resultado"), g("estado") or "decidida", int(f["id"])))
    elif g("que"):
        K.anotar(con, g("que"), quien=request.session.get("user"), por_que=g("por_que"), esperado=g("esperado"),
                 revisar=g("revisar"), fecha=g("fecha"))
    con.commit()
    return RedirectResponse("/bitacora", 303)


@app.get("/ficha", response_class=HTMLResponse)
def ficha_page(request: Request):
    user(request)
    return page(request, "ficha.html", texto=K.ficha(db()), msg=request.session.pop("msg", None))


@app.post("/ficha")
async def ficha_post(request: Request):
    f = await form(request)
    t = str(f.get("texto") or "").strip()
    if t:
        K.guardar_ficha(db(), t[:8000])
        request.session["msg"] = "Ficha guardada. El asistente la usa desde la próxima pregunta."
    return RedirectResponse("/ficha", 303)


PANEL_CHAT = -1      # conversación del panel (tiene memoria propia, como un chat más)


def _ultima_respuesta(con, extra):
    """La última pregunta y respuesta hecha desde el panel, si es de la última hora."""
    h = (con.execute("SELECT hasta_id FROM asesor_resumen WHERE chat_id=?", (PANEL_CHAT,)).fetchone() or [0])[0] or 0
    rows = con.execute("SELECT rol, texto, creado FROM asesor_msg WHERE chat_id=? AND id > ? ORDER BY id DESC LIMIT 2",
                       (PANEL_CHAT, h)).fetchall()
    if len(rows) < 2 or rows[0]["rol"] != "assistant":
        return None
    from datetime import datetime as _dt
    if (_dt.now() - _dt.fromisoformat(rows[0]["creado"])).total_seconds() > 3600:
        return None
    return {"pregunta": rows[1]["texto"], "texto": rows[0]["texto"], **(extra or {})}


@app.get("/asesor", response_class=HTMLResponse)
def asesor_page(request: Request):
    user(request)
    con = db()
    from . import asesor as AS
    from . import claves
    from . import memoria as M
    inf = con.execute("SELECT * FROM asesor_informe ORDER BY id DESC LIMIT 1").fetchone()
    props = [dict(r) for r in con.execute("SELECT * FROM decision WHERE origen='asesor' ORDER BY id DESC LIMIT 30")]
    par = {r["clave"]: r["valor"] for r in con.execute("SELECT * FROM parametro WHERE clave LIKE 'asesor_%'")}
    return page(request, "asesor.html", informe=dict(inf) if inf else None, props=props, uso=AS.resumen_uso(con),
                sombra=par.get("asesor_sombra", "1") == "1", grupo=bool(par.get("asesor_grupo")), claves=claves.estado(),
                respuesta=_ultima_respuesta(con, request.session.pop("asesor_resp", None)), pregunta="",
                msg=request.session.pop("msg", None), meses=K.MESES, motivos=AS.MOTIVOS,
                memoria=[dict(x, contenido=M.leer(con, x["ruta"])) for x in M.listar(con)],
                tareas=[dict(r) for r in con.execute("SELECT t.*, d.que FROM tarea t JOIN decision d ON d.id=t.decision_id ORDER BY t.id DESC LIMIT 15")],
                acciones=[dict(r) for r in con.execute("SELECT * FROM asesor_accion ORDER BY id DESC LIMIT 40")])


@app.post("/asesor")
async def asesor_post(request: Request):
    f = await form(request)
    con = db()
    from . import asesor as AS
    acc = f.get("accion")
    u = request.session.get("user") or ""
    if acc == "preguntar" and str(f.get("pregunta") or "").strip():
        q = str(f["pregunta"]).strip()[:2000]
        try:
            r = AS.preguntar(con, q, chat_id=PANEL_CHAT, usuario=u, modo="fondo" if f.get("fondo") else "normal", tipo="panel")
            # la respuesta queda en la base (la cookie de sesión no aguanta textos largos); aquí solo lo chico
            request.session["asesor_resp"] = {"usd": round(r["usd"], 3), "modelo": r["modelo"], "aviso": r["aviso"]}
        except AS.ErrorAsesor as e:
            request.session["msg"] = str(e)
        except Exception:
            log.exception("asesor desde el panel")
            request.session["msg"] = "El asesor no pudo responder. Inténtalo de nuevo en un rato."
    elif acc == "aprobar":
        AS.resolver(con, int(f["id"]), "a", u)
        AS.tareas_de(con, int(f["id"]))
    elif acc == "descartar":
        AS.resolver(con, int(f["id"]), "d", u)
        if f.get("motivo") in AS.MOTIVOS:
            AS.motivo(con, int(f["id"]), f["motivo"], u)
    elif acc == "calificar":
        con.execute("UPDATE decision SET calificacion=? WHERE id=?", (str(f.get("valor") or "")[:200], int(f["id"])))
        con.commit()
    elif acc == "ajustes":
        con.execute("INSERT OR REPLACE INTO parametro VALUES ('asesor_sombra', ?)", ("1" if f.get("sombra") else "0",))
        try:
            t = float(str(f.get("tope") or "50").replace(",", "."))
            con.execute("INSERT OR REPLACE INTO parametro VALUES ('asesor_tope_usd', ?)", (str(max(1.0, min(t, 500.0))),))
        except ValueError:
            pass
        con.commit()
        request.session["msg"] = "Ajustes guardados."
    elif acc == "nueva":
        AS.olvidar(con, PANEL_CHAT)
    elif acc == "memoria":
        from . import memoria as M
        try:
            if f.get("borrar"):
                M.borrar(con, str(f["ruta"]), por=u)
            else:
                M.escribir(con, str(f.get("ruta") or ""), str(f.get("contenido") or ""), por=u)
            request.session["msg"] = "Memoria guardada. El asesor la usa desde la próxima pregunta."
        except M.ErrorMemoria as e:
            request.session["msg"] = str(e)
    return RedirectResponse("/asesor", 303)


# ================================================================ chat del asesor (en todas las páginas)

def _chat_de(usuario):
    """Cada persona tiene su conversación del panel (la de Guille es la -1, que ya tenía historia)."""
    return -2 if "javi" in (usuario or "").lower() else PANEL_CHAT


def _api_csrf(request: Request):
    u = user(request)
    if not secrets.compare_digest(request.headers.get("x-csrf", ""), request.session.get("csrf", "x")):
        raise HTTPException(403, "Sesión expirada, recarga la página")
    return u


def _propuesta_json(con, i):
    d = con.execute("SELECT id, que, por_que, quien, impacto, como_medir, revisar, estado FROM decision WHERE id=?", (i,)).fetchone()
    return dict(d) if d else None


SUGERENCIAS = {
    None: ["¿Cómo vamos este mes contra la meta?", "¿Qué es lo más importante que deberíamos cambiar ahora?", "¿Qué haría para el aniversario del 11?"],
    "Inicio": ["Explícame estos números en simple", "¿Qué es lo más importante que deberíamos cambiar ahora?", "¿Cómo vamos contra la meta del mes?"],
    "Ventas": ["¿Por qué bajó la venta esta semana?", "¿Los turnos calzan con las horas de más venta?", "¿Conviene abrir los sábados en la tarde?"],
    "Productos": ["¿Qué precio debería revisar primero?", "¿Qué producto conviene sacar o cambiar?", "Simula subir el latte a $3.790"],
    "Stock": ["¿La merma de este mes es normal?", "¿Qué estamos pidiendo de más?", "¿Qué se vence primero?"],
    "Compras": ["¿Qué proveedor subió más este año?", "¿Dónde podemos bajar costos?", "¿Algún gasto raro este mes?"],
    "Resultados": ["¿Por qué ganamos menos este mes?", "¿Qué nos falta para llegar al 25% de ganancia?", "¿Cuánto tenemos que apartar para impuestos?"],
    "Negocio": ["¿Qué fecha especial viene y qué hacemos?", "Revisa la estrategia y dime qué cambiarías", "¿Qué aprendimos de las últimas decisiones?"],
}


@app.get("/api/asesor")
def api_asesor(request: Request, seccion: str = ""):
    u = user(request)
    con = db()
    chat = _chat_de(u)
    rows = con.execute("SELECT id, rol, texto, creado FROM asesor_msg WHERE chat_id=? ORDER BY id DESC LIMIT 40", (chat,)).fetchall()
    corte = (con.execute("SELECT hasta_id FROM asesor_resumen WHERE chat_id=?", (chat,)).fetchone() or [0])[0] or 0
    msgs = [{"id": r["id"], "rol": r["rol"], "texto": r["texto"], "creado": r["creado"], "antiguo": r["id"] <= corte} for r in reversed(rows)]
    props = [dict(r) for r in con.execute("SELECT id, que, por_que, quien, impacto, como_medir, revisar, estado FROM decision "
                                          "WHERE origen='asesor' AND estado='propuesta' ORDER BY id DESC LIMIT 5")]
    t = con.execute("SELECT id FROM asesor_trabajo WHERE usuario=? AND estado='pensando' AND creado > ? ORDER BY creado DESC LIMIT 1",
                    (u, (datetime.now() - timedelta(minutes=10)).isoformat(timespec="seconds"))).fetchone()
    from . import asesor as AS
    return {"mensajes": msgs, "propuestas": props, "trabajo": t["id"] if t else None, "puede_aprobar": "javi" not in u.lower(),
            "sugerencias": SUGERENCIAS.get(seccion or None, SUGERENCIAS[None]), "gasto": AS.resumen_uso(con),
            "nombre": AS.nombre(u), "motivos": AS.MOTIVOS}


def _trabajar(tid, texto, usuario, chat, modo, adjuntos):
    """Corre la pregunta en segundo plano, con su propia conexión, y deja los pasos y la respuesta en asesor_trabajo."""
    from . import asesor as AS
    con = connect(DB_PATH)
    pasos = []

    def avisar(p):
        pasos.append(p)
        con.execute("UPDATE asesor_trabajo SET pasos=? WHERE id=?", (json.dumps(pasos, ensure_ascii=False), tid))
        con.commit()
    try:
        r = AS.preguntar(con, texto, chat_id=chat, usuario=usuario, modo=modo, tipo="panel", adjuntos=adjuntos or None,
                         avisar=avisar, formato="panel")
        res = {"texto": r["texto"], "aviso": r["aviso"], "usd": round(r["usd"], 3), "modelo": r["modelo"],
               "propuestas": [_propuesta_json(con, i) for i in r["propuestas"]]}
        estado = "listo"
    except AS.ErrorAsesor as e:
        res, estado = {"error": str(e)}, "error"
    except Exception:
        log.exception("asesor en el chat del panel")
        res, estado = {"error": "Algo falló al responder. Inténtalo de nuevo en un rato."}, "error"
    con.execute("UPDATE asesor_trabajo SET estado=?, respuesta=?, terminado=? WHERE id=?",
                (estado, json.dumps(res, ensure_ascii=False), datetime.now().isoformat(timespec="seconds"), tid))
    con.commit()
    con.close()


@app.post("/api/asesor/preguntar")
async def api_asesor_preguntar(request: Request):
    import threading
    u = _api_csrf(request)
    b = await request.json()
    texto = str(b.get("texto") or "").strip()[:6000]
    adj = []
    for a in (b.get("adjuntos") or [])[:3]:
        tipo, datos = str(a.get("tipo", "")), str(a.get("datos", ""))
        if tipo not in ("image/jpeg", "image/png", "image/webp", "application/pdf") or len(datos) > 11_000_000:
            raise HTTPException(400, "Solo fotos (JPG, PNG, WEBP) o PDF de hasta 8 MB.")
        adj.append({"type": "document" if tipo == "application/pdf" else "image", "source": {"type": "base64", "media_type": tipo, "data": datos}})
    if not texto and not adj:
        raise HTTPException(400, "Escribe una pregunta.")
    if adj and not texto:
        texto = "Te mando esto. Dime qué ves y qué significa para Lazzy, con números si aplica."
    pagina = b.get("pagina") or {}
    if pagina.get("titulo"):
        ctx = f"[Estoy mirando la página «{str(pagina.get('titulo'))[:80]}» del panel"
        if pagina.get("texto"):
            ctx += ". Lo que se ve en pantalla (resumen):\n" + str(pagina["texto"])[:3500]
        texto = ctx + "]\n\n" + texto
    tid = secrets.token_hex(8)
    chat = _chat_de(u)
    db().execute("INSERT INTO asesor_trabajo(id,usuario,chat_id,estado,pasos,creado) VALUES (?,?,?,?,?,?)",
                 (tid, u, chat, "pensando", "[]", datetime.now().isoformat(timespec="seconds")))
    db().commit()
    threading.Thread(target=_trabajar, args=(tid, texto, u, chat, "fondo" if b.get("fondo") else "normal", adj), daemon=True).start()
    return {"trabajo": tid}


@app.get("/api/asesor/trabajo/{tid}")
def api_asesor_trabajo(request: Request, tid: str):
    u = user(request)
    r = db().execute("SELECT * FROM asesor_trabajo WHERE id=? AND usuario=?", (tid, u)).fetchone()
    if not r:
        raise HTTPException(404, "No existe")
    return {"estado": r["estado"], "pasos": json.loads(r["pasos"] or "[]"), "respuesta": json.loads(r["respuesta"]) if r["respuesta"] else None}


@app.post("/api/asesor/propuesta")
async def api_asesor_propuesta(request: Request):
    from . import asesor as AS
    u = _api_csrf(request)
    if "javi" in u.lower():
        raise HTTPException(403, "Las propuestas las aprueba Guille.")
    b = await request.json()
    con, i = db(), int(b["id"])
    if b.get("accion") == "aprobar":
        nota = AS.resolver(con, i, "a", u)
        AS.tareas_de(con, i)
    else:
        nota = AS.resolver(con, i, "d", u)
        if b.get("motivo") in AS.MOTIVOS:
            nota = AS.motivo(con, i, b["motivo"], u) or nota
    return {"nota": nota, "propuesta": _propuesta_json(con, i)}


@app.post("/api/asesor/nueva")
async def api_asesor_nueva(request: Request):
    from . import asesor as AS
    u = _api_csrf(request)
    AS.olvidar(db(), _chat_de(u))
    return {"ok": True}



# ================================================================ conexión con FUDO (API)

@app.get("/fudo", response_class=HTMLResponse)
def fudo_page(request: Request):
    user(request)
    from . import fudo_api as FA
    from . import claves
    con = db()
    ej = con.execute("SELECT json FROM fudo_venta WHERE estado='CLOSED' ORDER BY cerrado DESC LIMIT 1").fetchone()
    items = []
    if ej:
        vid = json.loads(ej[0])["id"]
        items = [dict(r) for r in con.execute("SELECT * FROM fudo_item WHERE venta_id=?", (int(vid),))]
    prods = con.execute("SELECT COUNT(*) n, SUM(control_stock) st, SUM(activo) act FROM fudo_producto").fetchone()
    rg = con.execute("SELECT MIN(f.fecha), MAX(f.fecha) FROM fudo_venta f WHERE EXISTS (SELECT 1 FROM venta_producto v WHERE v.fecha=f.fecha)").fetchone()
    ver = FA.verificar(con, rg[0], rg[1]) if rg and rg[0] and not FA._param(con, "fudo_oficial") else None
    return page(request, "fudo.html", ver=ver, ver_rango=f"{rg[0]} al {rg[1]}" if ver else "", claves=claves.estado(), est=FA.estado(con), comp=FA.comparar(con),
                ejemplo=json.dumps(json.loads(ej[0]), ensure_ascii=False, indent=1)[:6000] if ej else None, items=items,
                prods=dict(prods), msg=request.session.pop("msg", None),
                medios=[dict(r) for r in con.execute("SELECT medio, COUNT(*) n, SUM(monto) m FROM fudo_pago GROUP BY medio ORDER BY m DESC")])


@app.post("/fudo")
async def fudo_post(request: Request):
    f = await form(request)
    from . import fudo_api as FA
    from . import claves
    if f.get("accion") == "sincronizar":
        import threading

        def correr():
            c2 = connect(DB_PATH)
            try:
                FA.ciclo(c2)
            except Exception:
                log.exception("sincronizar FUDO desde el panel")
            finally:
                c2.close()
        threading.Thread(target=correr, daemon=True).start()
        request.session["msg"] = "Sincronizando en segundo plano. Recarga en un minuto."
        return RedirectResponse("/fudo", 303)
    k, s_ = str(f.get("api_key") or "").strip(), str(f.get("api_secret") or "").strip()
    try:
        claves.guardar(fudo_key=k or None, fudo_secret=s_ or None)
        request.session["msg"] = "Conectado con FUDO. La primera sincronización parte en menos de un minuto."
    except ValueError as e:
        request.session["msg"] = str(e)
    return RedirectResponse("/fudo", 303)
