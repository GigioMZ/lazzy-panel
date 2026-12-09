"""El día en curso, con las ventas que llegan de FUDO cada 15 minutos: cuánto llevamos contra un día normal a esta
misma hora, cuánto lleva cada turno, qué se vende a qué hora, y los avisos que solo sirven si llegan el mismo día."""
from datetime import date, datetime, timedelta

from . import insights as I
from .contexto import DIAS


def _min(dt):
    return dt.hour * 60 + dt.minute


def _ventas_dia(con, fecha):
    """Ventas cerradas de un día: (minuto del día en que se abrió, minuto en que se cerró, cobrado)."""
    out = []
    for r in con.execute("SELECT creado, cerrado, total FROM fudo_venta WHERE fecha=? AND estado='CLOSED'", (fecha,)):
        a = datetime.fromisoformat(r["creado"]) if r["creado"] else None
        c = datetime.fromisoformat(r["cerrado"]) if r["cerrado"] else a
        if c:
            out.append((_min(a or c), _min(c), r["total"] or 0))
    return out


def comparables(con, hoy, n=4):
    """Los últimos n días del mismo día de la semana con ventas en la API (sin feriados ni fechas especiales)."""
    especiales = set()
    try:
        from . import contexto as K
        especiales = {d.isoformat() if hasattr(d, "isoformat") else d for d in K.dias_especiales(con, hoy - timedelta(days=7 * 12), hoy)}
    except Exception:
        pass
    out, d = [], hoy - timedelta(days=7)
    while len(out) < n and d > hoy - timedelta(days=7 * 12):
        f = d.isoformat()
        if f not in especiales and con.execute("SELECT 1 FROM fudo_venta WHERE fecha=? AND estado='CLOSED' LIMIT 1", (f,)).fetchone():
            out.append(f)
        d -= timedelta(days=7)
    return out


def feriado(con, dia):
    """Nombre del feriado o fecha especial de un día (para no compararlo como un día normal), o None."""
    try:
        r = con.execute("SELECT nombre FROM calendario WHERE fecha <= ? AND COALESCE(hasta, fecha) >= ? AND "
                        "julianday(COALESCE(hasta, fecha)) - julianday(fecha) <= 2 ORDER BY tipo='feriado' DESC LIMIT 1",
                        (dia.isoformat(), dia.isoformat())).fetchone()
        return r["nombre"] if r else None
    except Exception:
        return None


def venta_hoy(con, ahora=None):
    ahora = ahora or datetime.now()
    hoy = ahora.date()
    m = _min(ahora)
    vs = _ventas_dia(con, hoy.isoformat())
    total, n = sum(v[2] for v in vs), len(vs)
    comp = comparables(con, hoy)
    a_esta_hora, del_dia = [], []
    for f in comp:
        x = _ventas_dia(con, f)
        a_esta_hora.append(sum(v[2] for v in x if v[1] <= m))
        del_dia.append(sum(v[2] for v in x))
    normal = sum(a_esta_hora) / len(a_esta_hora) if a_esta_hora else None
    normal_dia = sum(del_dia) / len(del_dia) if del_dia else None
    proyeccion = round(total / normal * normal_dia) if normal and normal_dia and normal >= normal_dia * 0.15 else None
    top = con.execute("SELECT i.producto, SUM(i.cantidad) q FROM fudo_item i JOIN fudo_venta v ON v.id=i.venta_id WHERE v.fecha=? "
                      "AND v.estado='CLOSED' AND i.cancelado=0 AND i.padre_id IS NULL GROUP BY 1 ORDER BY q DESC LIMIT 5", (hoy.isoformat(),)).fetchall()
    return {"fecha": hoy, "total": round(total), "ventas": n, "ticket": round(total / n) if n else 0, "normal": round(normal) if normal is not None else None,
            "normal_dia": round(normal_dia) if normal_dia is not None else None, "proyeccion": proyeccion, "dias_comp": comp,
            "turnos": por_turno(con, hoy, vs), "top": [(r["producto"], r["q"]) for r in top]}


def por_turno(con, dia, ventas=None):
    """Venta de cada persona en un día, venta por venta (según la hora en que se abrió cada una)."""
    from .gastos import _horas, turnos
    ventas = ventas if ventas is not None else _ventas_dia(con, dia.isoformat())
    ts = [t for t in turnos(con) if t["dia"] == dia.weekday()]
    out = {}
    for a, _, monto in ventas:
        quien = next((t["persona"] for t in ts if _horas(t["desde"]) * 60 <= a < _horas(t["hasta"]) * 60), "fuera de turno")
        out[quien] = out.get(quien, 0) + monto
    return {k: round(v) for k, v in out.items()}


def texto_venta(con, ahora=None):
    ahora = ahora or datetime.now()
    v = venta_hoy(con, ahora)
    from . import fudo_api as FA
    if not FA._param(con, "fudo_oficial"):
        return "Todavía no está la conexión con FUDO: la venta del día llega cuando se conecta la API (Configuración → Conexión con FUDO)."
    c = I.clp
    ult = (FA._param(con, "fudo_ultimo") or "")[11:16]
    dia = f"{DIAS[v['fecha'].weekday()]} {v['fecha'].day}/{v['fecha'].month}"
    if not v["ventas"]:
        t = [f"💰 Hoy ({dia}) todavía no hay ventas cerradas en FUDO (revisado a las {ult})."]
    elif v["ventas"] == 1:
        t = [f"💰 Hoy ({dia}), ventas cerradas hasta las {ult}: {c(v['total'])} en 1 venta."]
    else:
        t = [f"💰 Hoy ({dia}), ventas cerradas hasta las {ult}: {c(v['total'])} en {v['ventas']} ventas (promedio {c(v['ticket'])})."]
    especial = feriado(con, v["fecha"])
    if especial:
        t.append(f"Ojo: hoy es {especial}, así que no es un {DIAS[v['fecha'].weekday()]} normal.")
    if v["normal"] is not None:
        base = f"Un {DIAS[v['fecha'].weekday()]} normal a esta hora lleva {c(v['normal'])} (promedio de los últimos {len(v['dias_comp'])})"
        if v["normal"] < 20000 or v["ventas"] < 3:      # con montos chicos el % engaña (1 venta = +400%)
            t.append(base + ". Todavía es temprano para comparar.")
        else:
            dif = (v["total"] / v["normal"] - 1) * 100
            t.append(base + ": " + ("vamos igual." if abs(dif) < 5 else f"vamos {abs(dif):.0f}% {'arriba' if dif > 0 else 'abajo'}."))
            if v["proyeccion"]:
                t.append(f"A este ritmo el día cerraría en ~{c(v['proyeccion'])} (un día normal cierra en {c(v['normal_dia'])}).")
    if v["turnos"] and v["ventas"]:
        t.append("Por turno: " + ", ".join(f"{k} {c(x)}" for k, x in v["turnos"].items()) + ".")
    if v["top"]:
        t.append("Lo más vendido: " + ", ".join(f"{p} {q:g}" for p, q in v["top"]) + ".")
    return "\n".join(t)


def horas_producto(con, desde, hasta, n=12):
    """Qué se vende a qué hora: los n productos más vendidos y su cantidad por hora (de apertura de la venta)."""
    filas = con.execute(
        "SELECT i.producto p, CAST(substr(v.creado, 12, 2) AS INTEGER) h, SUM(i.cantidad) q FROM fudo_item i JOIN fudo_venta v ON v.id=i.venta_id "
        "WHERE v.fecha BETWEEN ? AND ? AND v.estado='CLOSED' AND i.cancelado=0 AND i.padre_id IS NULL AND i.producto IS NOT NULL "
        "AND v.creado IS NOT NULL GROUP BY 1, 2", (desde, hasta)).fetchall()
    tot = {}
    for r in filas:
        tot[r["p"]] = tot.get(r["p"], 0) + r["q"]
    top = sorted(tot, key=lambda p: -tot[p])[:n]
    horas = sorted({r["h"] for r in filas if r["p"] in top})
    tabla = {p: {h: 0 for h in horas} for p in top}
    for r in filas:
        if r["p"] in tabla:
            tabla[r["p"]][r["h"]] += r["q"]
    return {"horas": horas, "filas": [{"producto": p, "total": tot[p], "por_hora": [tabla[p][h] for h in horas],
                                        "pico": max(horas, key=lambda h: tabla[p][h]) if horas else None} for p in top]}


# ---------------------------------------------------------------- avisos del mismo día

CORTES = {0: (13, 17), 1: (13, 17), 2: (13, 17), 3: (13, 17), 4: (13, 17), 5: (12,)}   # lun-vie 13 y 17 h; sáb 12 h


def _una_vez(con, clave):
    if con.execute("SELECT 1 FROM parametro WHERE clave=?", (clave,)).fetchone():
        return False
    con.execute("INSERT INTO parametro VALUES (?, '1')", (clave,))
    con.commit()
    return True


def dia_flojo(con, ahora):
    """A media jornada: si hoy vamos muy por debajo de un día normal a esta hora (menos del 60%), una vez por corte."""
    corte = next((h for h in CORTES.get(ahora.weekday(), ()) if ahora.hour == h), None)
    if corte is None or not _una_vez(con, f"flojo:{ahora.date()}:{corte}"):
        return None
    v = venta_hoy(con, ahora)
    if not v["normal"] or v["normal"] < 20000 or v["total"] >= v["normal"] * 0.6 or feriado(con, ahora.date()):
        return None
    c = I.clp
    return (f"📉 Hoy va flojo: a las {corte}:00 llevamos {c(v['total'])} en {v['ventas']} ventas; un {DIAS[ahora.weekday()]} normal a esta hora lleva "
            f"{c(v['normal'])} ({100 * (1 - v['total'] / v['normal']):.0f}% menos). Todavía queda día para moverlo (historia en Instagram, "
            "combo del día, algo de vitrina por vencer).")


def vitrina_tarde(con, ahora):
    """A las 16:00, con las ventas reales de hoy: lo de vitrina cuyo último día es hoy y que todavía queda."""
    from . import vitrina as VT
    from . import finance as F
    if not VT.ACTIVA or ahora.hour != 16 or ahora.weekday() == 6 or not _una_vez(con, f"vitrina_tarde:{ahora.date()}"):
        return None
    lotes = [x for x in VT.estado(con, ahora.date(), con_hoy=True) if x["dias"] == 0 and x["quedan"] >= 0.5]
    if not lotes:
        return None
    cfg = F.load_cfg(con)
    t = ["🍰 Vitrina, último día hoy (con lo vendido hasta ahora):"]
    for x in lotes:
        t.append(f"• {VT.texto_lote(x)}. {VT.idea(con, cfg, x['producto'], max(round(x['quedan']), 1))}.")
    return "\n".join(t)


def revisar(con, ahora, asesor=False):
    """Lo corre el bot en cada vuelta; cada aviso se dispara solo una vez en su hora. El día flojo es una señal de
    negocio: con el asesor activo pasa por él; la vitrina es operativa y va directo."""
    from . import fudo_api as FA
    from . import seguimiento as S
    if not FA.oficial(con):
        return []
    out = []
    t = dia_flojo(con, ahora)
    if t:
        if asesor:
            con.execute("INSERT INTO asesor_senal(fecha,texto) VALUES (?,?)", (ahora.isoformat(timespec="seconds"), t))
            con.commit()
        else:
            S.notificar(con, t)
        out.append(t)
    t = vitrina_tarde(con, ahora)
    if t:
        S.notificar(con, t)
        out.append(t)
    return out
