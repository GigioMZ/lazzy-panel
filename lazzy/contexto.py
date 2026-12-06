"""Memoria del negocio: calendario de eventos (propios, comerciales y feriados), clima diario de La Florida y bitácora
de decisiones. Sirve para explicar por qué un día vendió distinto y para medir cada evento contra días normales."""
import calendar
from datetime import date, datetime, timedelta

import httpx

LAT, LON = -33.52, -70.59          # La Florida, Santiago
TIPOS = {"propio": "Evento propio", "comercial": "Fecha comercial", "feriado": "Feriado", "hito": "Hito"}
MESES = ["ene", "feb", "mar", "abr", "may", "jun", "jul", "ago", "sep", "oct", "nov", "dic"]
DIAS = ["lunes", "martes", "miércoles", "jueves", "viernes", "sábado", "domingo"]


def _domingo(y, m, n):
    """El n-ésimo domingo del mes."""
    d = [x for x in calendar.Calendar().itermonthdates(y, m) if x.month == m and x.weekday() == 6]
    return d[n - 1]


def comerciales(y):
    """Fechas que mueven la venta de un café, cada año."""
    return [(date(y, 2, 14), None, "San Valentín", "comercial"),
            (date(y, 3, 1), date(y, 3, 7), "Vuelta a clases (aprox.)", "comercial"),
            (_domingo(y, 5, 2), None, "Día de la Madre", "comercial"),
            (_domingo(y, 6, 3), None, "Día del Padre", "comercial"),
            (date(y, 10, 1), None, "Día Internacional del Café", "comercial"),
            (date(y, 10, 31), None, "Halloween", "comercial"),
            (date(y, 12, 21), None, "Inicio del verano", "comercial"),
            (date(y, 12, 11), None, f"Aniversario Lazzy ({y})", "propio")]


def sembrar(con, hoy=None):
    """Fechas comerciales y aniversarios del año pasado, este y el próximo (no duplica)."""
    hoy = hoy or date.today()
    n = 0
    for y in (hoy.year - 1, hoy.year, hoy.year + 1):
        for f, h, nombre, tipo in comerciales(y):
            n += agregar(con, f, nombre, tipo, hasta=h, origen="auto")
    con.commit()
    return n


def agregar(con, fecha, nombre, tipo="propio", hasta=None, nota=None, medir=None, origen="panel"):
    """Agrega un evento si no existe uno con la misma fecha y nombre. Devuelve 1 si lo agregó."""
    fecha = fecha.isoformat() if isinstance(fecha, date) else fecha
    hasta = hasta.isoformat() if isinstance(hasta, date) else hasta
    if con.execute("SELECT 1 FROM calendario WHERE fecha=? AND nombre=?", (fecha, nombre)).fetchone():
        return 0
    con.execute("INSERT INTO calendario(fecha,hasta,nombre,tipo,nota,medir,origen,creado) VALUES (?,?,?,?,?,?,?,?)",
                (fecha, hasta, nombre, tipo, nota, medir, origen, datetime.now().isoformat(timespec="seconds")))
    return 1


def eventos(con, desde, hasta):
    """Eventos que tocan el rango [desde, hasta]."""
    return [dict(r) for r in con.execute(
        "SELECT * FROM calendario WHERE fecha <= ? AND COALESCE(hasta, fecha) >= ? ORDER BY fecha, tipo",
        (hasta.isoformat(), desde.isoformat()))]


def dias_especiales(con, desde, hasta):
    """Días con un evento de un solo día o feriado (los rangos largos, como la vuelta a clases, no ensucian la base)."""
    out = set()
    for e in eventos(con, desde, hasta):
        a = date.fromisoformat(e["fecha"])
        b = date.fromisoformat(e["hasta"]) if e["hasta"] else a
        if (b - a).days <= 2:
            while a <= b:
                out.add(a.isoformat())
                a += timedelta(days=1)
    return out


# ---------------------------------------------------------------- clima y feriados (servicios gratis, sin clave)

def _clima_filas(j, fuente):
    d = j.get("daily") or {}
    return [(f, tx, tn, ll, c, fuente) for f, tx, tn, ll, c in zip(
        d.get("time", []), d.get("temperature_2m_max", []), d.get("temperature_2m_min", []),
        d.get("precipitation_sum", []), d.get("weather_code", []))]


def actualizar(con, hoy=None, http=httpx, forzar=False):
    """Una vez al día: clima (los últimos 92 días reales y 7 de pronóstico; la primera vez, todo el historial de ventas)
    y feriados de Chile de este año y el próximo. Si un servicio falla, sigue con lo demás."""
    hoy = hoy or date.today()
    ult = (con.execute("SELECT valor FROM parametro WHERE clave='contexto_actualizado'").fetchone() or [""])[0]
    if ult == hoy.isoformat() and not forzar:
        return {"hecho": False}
    sembrar(con, hoy)
    res = {"hecho": True, "clima": 0, "feriados": 0, "errores": []}
    vars_ = "temperature_2m_max,temperature_2m_min,precipitation_sum,weather_code"
    try:
        primera = con.execute("SELECT MIN(fecha) FROM clima WHERE fuente='real'").fetchone()[0]
        inicio = con.execute("SELECT MIN(fecha) FROM venta_hora").fetchone()[0]
        filas = []
        if inicio and (not primera or primera > inicio):
            fin = (hoy - timedelta(days=90)).isoformat()
            if inicio < fin:
                j = http.get("https://archive-api.open-meteo.com/v1/archive", timeout=30, params={
                    "latitude": LAT, "longitude": LON, "start_date": inicio, "end_date": fin, "daily": vars_,
                    "timezone": "America/Santiago"}).json()
                filas += _clima_filas(j, "real")
        j = http.get("https://api.open-meteo.com/v1/forecast", timeout=30, params={
            "latitude": LAT, "longitude": LON, "daily": vars_, "timezone": "America/Santiago",
            "past_days": 92, "forecast_days": 7}).json()
        filas += [(f, tx, tn, ll, c, "real" if f < hoy.isoformat() else "pronostico") for f, tx, tn, ll, c, _ in _clima_filas(j, "")]
        filas = [x for x in filas if x[1] is not None]
        con.executemany("INSERT OR REPLACE INTO clima(fecha,tmax,tmin,lluvia,codigo,fuente) VALUES (?,?,?,?,?,?)", filas)
        res["clima"] = len(filas)
    except Exception as e:      # sin internet o servicio caído: el resto del panel sigue igual
        res["errores"].append(f"clima: {e}")
    for y in (hoy.year, hoy.year + 1):
        try:
            r = http.get(f"https://date.nager.at/api/v3/PublicHolidays/{y}/CL", timeout=30)
            for h in r.json():
                if not h.get("counties"):        # solo los nacionales
                    res["feriados"] += agregar(con, h["date"], h.get("localName") or h["name"], "feriado", origen="auto")
        except Exception as e:
            res["errores"].append(f"feriados {y}: {e}")
    con.execute("INSERT OR REPLACE INTO parametro VALUES ('contexto_actualizado', ?)", (hoy.isoformat(),))
    con.commit()
    return res


def clima(con, desde, hasta):
    return {r["fecha"]: dict(r) for r in con.execute("SELECT * FROM clima WHERE fecha BETWEEN ? AND ?",
                                                     (desde.isoformat(), hasta.isoformat()))}


def texto_clima(c):
    if not c:
        return ""
    lluvia = f", lluvia {c['lluvia']:.0f} mm" if (c.get("lluvia") or 0) >= 1 else ""
    return f"{c['tmax']:.0f}°{lluvia}"


# ---------------------------------------------------------------- efecto de un día contra días normales

def _dia(con, f, medir=None):
    r = con.execute("SELECT COALESCE(SUM(bruto),0) b, COALESCE(SUM(tickets),0) t FROM venta_hora WHERE fecha=?", (f,)).fetchone()
    u = None
    if medir:
        u = con.execute("SELECT COALESCE(SUM(cantidad),0) FROM venta_producto WHERE fecha=? AND lower(producto) LIKE ?",
                        (f, f"%{medir.lower()}%")).fetchone()[0]
    return r["b"], r["t"], u


def efecto(con, fecha, medir=None, semanas=4):
    """Venta de un día contra el promedio de los mismos días de la semana anteriores (hasta `semanas`, saltando
    feriados, eventos y días sin venta). None si ese día todavía no tiene ventas cargadas."""
    d = date.fromisoformat(fecha) if isinstance(fecha, str) else fecha
    b, t, u = _dia(con, d.isoformat(), medir)
    if not b:
        return None
    especiales = dias_especiales(con, d - timedelta(days=7 * (semanas + 4)), d)
    base, f = [], d
    for _ in range(semanas + 4):
        f -= timedelta(days=7)
        if f.isoformat() in especiales:
            continue
        x = _dia(con, f.isoformat(), medir)
        if x[0]:
            base.append(x)
        if len(base) == semanas:
            break
    if not base:
        return None
    n = len(base)
    bb, bt = sum(x[0] for x in base) / n, sum(x[1] for x in base) / n
    out = {"fecha": d.isoformat(), "dia": DIAS[d.weekday()], "venta": b, "base": round(bb), "tickets": t, "base_tickets": round(bt, 1),
           "dif_pct": round(100 * (b / bb - 1)) if bb else None, "n_base": n, "medir": medir}
    if medir:
        bu = sum(x[2] for x in base) / n
        out.update({"unidades": u, "base_unidades": round(bu, 1)})
    return out


# ---------------------------------------------------------------- bitácora de decisiones

def anotar(con, que, quien=None, por_que=None, esperado=None, revisar=None, fecha=None, estado="decidida", origen="panel"):
    fecha = fecha or date.today().isoformat()
    cur = con.execute("INSERT INTO decision(fecha,que,por_que,quien,esperado,revisar,estado,origen,creado) VALUES (?,?,?,?,?,?,?,?,?)",
                      (fecha, que.strip(), por_que, quien, esperado, revisar, estado, origen, datetime.now().isoformat(timespec="seconds")))
    con.commit()
    return cur.lastrowid


def decisiones(con, n=200):
    return [dict(r) for r in con.execute("SELECT * FROM decision ORDER BY fecha DESC, id DESC LIMIT ?", (n,))]


def por_revisar(con, hoy=None):
    hoy = (hoy or date.today()).isoformat()
    return [dict(r) for r in con.execute("SELECT * FROM decision WHERE revisar IS NOT NULL AND revisar <= ? AND resultado IS NULL "
                                         "ORDER BY revisar", (hoy,))]


def resumen(con, hoy=None):
    """Texto corto para el asistente: próximos eventos con pronóstico, eventos recientes con su efecto y últimas decisiones."""
    hoy = hoy or date.today()
    cl = clima(con, hoy - timedelta(days=30), hoy + timedelta(days=7))
    out = []
    prox = eventos(con, hoy, hoy + timedelta(days=30))
    if prox:
        out.append("Próximos eventos: " + "; ".join(
            f"{e['fecha']} {e['nombre']}{' (' + texto_clima(cl.get(e['fecha'])) + ')' if cl.get(e['fecha']) else ''}" for e in prox))
    pas = [e for e in eventos(con, hoy - timedelta(days=60), hoy - timedelta(days=1)) if e["tipo"] in ("propio", "feriado", "comercial")]
    efs = []
    for e in pas:
        ef = efecto(con, e["fecha"], e.get("medir"))
        if ef:
            efs.append(f"{e['fecha']} {e['nombre']}: {ef['dif_pct']:+d}% contra {ef['dia']} normales")
    if efs:
        out.append("Eventos recientes: " + "; ".join(efs))
    llu = [f for f, c in sorted(cl.items()) if f < hoy.isoformat() and (c.get("lluvia") or 0) >= 1]
    if llu:
        out.append("Días con lluvia (últimos 30): " + ", ".join(llu))
    dec = decisiones(con, 8)
    if dec:
        out.append("Bitácora (últimas decisiones): " + "; ".join(f"{d['fecha']} {d['que']}" for d in dec))
    return "\n".join(out)


# ---------------------------------------------------------------- ficha del negocio (la lee el asistente en cada pregunta)

FICHA = """Lazzy Coffee: café de especialidad en Av. Vicuña Mackenna Oriente 6510, La Florida, Santiago. Abierto desde diciembre de 2023 (aniversario: 11 de diciembre).
Horario: lunes a viernes de 9:00 a 21:30; sábado de 10:00 a 14:00; domingo cerrado.
Equipo: Javi (lunes a viernes, 9:00 a 16:30, con sueldo); Tupaj (lunes a viernes, 16:30 a 21:30, y sábado). Guille decide y no saca sueldo.
Ubicación: entre dos estaciones de metro y cerca de dos malls (Florida Center y Plaza Vespucio). Local propio, sin arriendo. Wifi, enchufes y aire acondicionado.
Público principal: amantes del café de especialidad, no el cliente de café genérico.
Café: espresso con café de Café Cultura de origen africano (Etiopía, Ruanda), traído en exclusiva para Lazzy. Filtrados con Café Terrazul, con orígenes que rotan. Venden café en grano en bolsas de 250 g ($13.990).
Pastelería y sándwiches de emprendedores locales (Cake House, Paula Muñoz, Rivera López, Galletería María Fernanda); los sándwiches los hace el suegro de Guille. Dos opciones sin gluten que rotan. Leche vegetal: Orasi barista.
Descuentos: tarjeta de fidelidad de papel (50% en el 4° café y gratis el 8°, solo café) y descuento a vecinos. Viene la tarjeta digital (plan, Etapa 7).
Lo que se probó y no funcionó: delivery durante 2 años (casi no salían pedidos y costaba extra en FUDO). Foco solo en el local.
Lo que funcionó: anuncios en la franja de 14:00 a 16:00 (la más floja) la subieron 43%; los sándwiches crecieron mucho al promocionarlos. El ticket es sensible a las alzas: el NY Roll vendió bastante menos después de subir.
Picos y valles: de 18:00 a 21:00 es el peak natural; de 14:00 a 16:00, el valle.
Marketing: Google Maps es lo que más trae gente (ranking ~2° en café de especialidad en La Florida). Instagram @lazzy_coffee (~5.700 seguidores) lo maneja Guille por eventos. Anuncios: $50.000 al mes. Mayo 2026 fue el mes viral (un TikTok de un cliente): $4,72M sin IVA, el mejor del año.
Meta: $6.000.000 al mes con IVA a fines de 2027 y ganancia de 25% de la venta sin IVA (el 10% mejor de las cafeterías).
Tono de marca: cercano, simple, sin sonar a publicidad ni a texto de IA. Nunca nombrar a Café Robusta en contenido público.

Competencia (precios con IVA; completar y actualizar cada 6 meses):
- Café Robusta, Vicuña Mackenna Poniente 6650 (al frente): competidor principal. Más reseñas en Google. Precios: por confirmar.
- Hola Ola, Dr. Sotero del Río 77: latte $4.000 y cappuccino $4.000 (julio 2026). Lazzy: latte y cappuccino $3.490.
- Starbucks Florida Center (Vicuña Mackenna Oriente 6100) y Starbucks Plaza Vespucio: cadena; precios por confirmar.
- (Agregar 1 o 2 más que ustedes vean como competencia.)
Precios Lazzy (dic 2026): espresso $2.490; americano, flat white y cortado $2.990; latte, cappuccino y mocca $3.490; filtrado, chai, matcha y bebidas frías $3.990; cheesecake $4.490."""


def ficha(con):
    """La ficha vive en la memoria del asesor (negocio.md); se edita también desde Negocio → Ficha."""
    from . import memoria as M
    t = M.leer(con, "negocio.md")
    if t is not None:
        return t
    r = con.execute("SELECT valor FROM parametro WHERE clave='ficha_negocio'").fetchone()
    return r[0] if r else FICHA


def guardar_ficha(con, texto, por="panel"):
    from . import memoria as M
    M.escribir(con, "negocio.md", texto[:M.MAX], por)
