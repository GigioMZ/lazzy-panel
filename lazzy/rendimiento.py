"""Rendimiento de un producto en un período: cuánto se vendió (también dentro de combos), cuánto dejó, cómo viene
contra el período anterior, su lugar en la categoría, por semana o mes, por día de la semana, merma y cambios."""
from datetime import date, timedelta

from . import finance as F

RANGOS = [("30", "Último mes", 30), ("90", "3 meses", 90), ("180", "6 meses", 180), ("365", "12 meses", 365), ("todo", "Todo", None)]
DIAS = ["Lun", "Mar", "Mié", "Jue", "Vie", "Sáb", "Dom"]
MESES = ["ene", "feb", "mar", "abr", "may", "jun", "jul", "ago", "sep", "oct", "nov", "dic"]


def periodo(con, rango="180", desde=None, hasta=None):
    """(desde, hasta, clave). Termina en el último día con ventas cargadas, no hoy (FUDO se sube semanal)."""
    ult = con.execute("SELECT MAX(fecha) FROM venta_producto").fetchone()[0] or date.today().isoformat()
    if desde and hasta and desde <= hasta:
        return desde, hasta, ""
    dias = dict((k, d) for k, _, d in RANGOS).get(rango, 180)
    if dias is None:
        return con.execute("SELECT MIN(fecha) FROM venta_producto").fetchone()[0] or ult, ult, "todo"
    return (date.fromisoformat(ult) - timedelta(days=dias - 1)).isoformat(), ult, rango


def _unidades(con, p, a, b, combos):
    """Por fecha: (unidades solas, venta con IVA sola, unidades dentro de combos)."""
    out = {}
    for r in con.execute("SELECT fecha, SUM(cantidad) q, SUM(bruto) b FROM venta_producto WHERE producto=? AND fecha BETWEEN ? AND ? "
                         "GROUP BY 1", (p, a, b)):
        out[r["fecha"]] = [r["q"] or 0, r["b"] or 0, 0]
    if combos:
        q = f"SELECT fecha, SUM(cantidad) q FROM venta_producto WHERE producto IN ({','.join('?' * len(combos))}) AND fecha BETWEEN ? AND ? GROUP BY 1"
        for r in con.execute(q, (*combos, a, b)):
            out.setdefault(r["fecha"], [0, 0, 0])[2] += r["q"] or 0
    return out


def producto(con, cfg, p, a, b):
    iva = cfg["empresa"]["iva"]
    nombres = [r[0] for r in con.execute("SELECT DISTINCT producto FROM venta_producto")]
    combos = [n for n in nombres if "+" in n and p in F.componentes(n, nombres)]
    dias = _unidades(con, p, a, b, combos)
    q = sum(v[0] for v in dias.values())
    qc = sum(v[2] for v in dias.values())
    venta = sum(v[1] for v in dias.values())
    costo = (cfg["costo_producto"].get(p) or {}).get("costo")
    neto = venta / (1 + iva)
    ganancia = round(neto - q * costo) if costo is not None and q else None

    # período anterior de igual largo
    da, db = date.fromisoformat(a), date.fromisoformat(b)
    largo = (db - da).days + 1
    pa, pb = (da - timedelta(days=largo)).isoformat(), (da - timedelta(days=1)).isoformat()
    ant = _unidades(con, p, pa, pb, combos)
    q_ant = sum(v[0] for v in ant.values())
    abiertos = con.execute("SELECT COUNT(DISTINCT fecha) FROM venta_hora WHERE fecha BETWEEN ? AND ?", (a, b)).fetchone()[0] or \
        len(dias) or 1
    abiertos_ant = con.execute("SELECT COUNT(DISTINCT fecha) FROM venta_hora WHERE fecha BETWEEN ? AND ?", (pa, pb)).fetchone()[0]

    # lugar en su categoría (unidades solas en el período)
    cat = con.execute("SELECT categoria FROM venta_producto WHERE producto=? ORDER BY fecha DESC LIMIT 1", (p,)).fetchone()
    lugar = None
    if cat:
        ranking = [r[0] for r in con.execute("SELECT producto FROM venta_producto WHERE categoria=? AND fecha BETWEEN ? AND ? "
                                             "AND producto NOT LIKE '%+%' GROUP BY 1 ORDER BY SUM(cantidad) DESC", (cat[0], a, b))]
        if p in ranking:
            lugar = {"n": ranking.index(p) + 1, "de": len(ranking), "categoria": cat[0]}

    # serie: por semana hasta ~6 meses, por mes si es más largo
    mensual = largo > 200
    serie = {}
    for f, (u, v, c) in dias.items():
        d = date.fromisoformat(f)
        k = f[:7] if mensual else (d - timedelta(days=d.weekday())).isoformat()
        s = serie.setdefault(k, [0, 0, 0])
        s[0] += u
        s[1] += v
        s[2] += c
    claves = []
    if mensual:
        y, m = da.year, da.month
        while (y, m) <= (db.year, db.month):
            claves.append(f"{y}-{m:02d}")
            y, m = (y + 1, 1) if m == 12 else (y, m + 1)
        etiqueta = lambda k: f"{MESES[int(k[5:7]) - 1]} {k[2:4]}"
    else:
        d = da - timedelta(days=da.weekday())
        while d <= db:
            claves.append(d.isoformat())
            d += timedelta(days=7)
        etiqueta = lambda k: f"{int(k[8:10])} {MESES[int(k[5:7]) - 1]}"
    grafico = {"labels": [etiqueta(k) for k in claves], "solos": [round(serie.get(k, [0])[0]) for k in claves],
               "combos": [round(serie.get(k, [0, 0, 0])[2]) for k in claves],
               "precio": [round(serie[k][1] / serie[k][0]) if k in serie and serie[k][0] else None for k in claves],
               "periodo": "mes" if mensual else "semana"}

    # día de la semana: promedio de unidades por día abierto
    abiertos_dia = [0] * 7
    for r in con.execute("SELECT DISTINCT fecha FROM venta_hora WHERE fecha BETWEEN ? AND ?", (a, b)):
        abiertos_dia[date.fromisoformat(r[0]).weekday()] += 1
    por_dia = [0.0] * 7
    for f, (u, _, c) in dias.items():
        por_dia[date.fromisoformat(f).weekday()] += u + c
    semana = [{"dia": DIAS[i], "prom": round(por_dia[i] / abiertos_dia[i], 1)} for i in range(7) if abiertos_dia[i]]

    merma = con.execute("SELECT -SUM(cantidad) FROM stock_entrada WHERE producto=? AND origen LIKE 'merma%' AND fecha BETWEEN ? AND ?",
                        (p, a, b)).fetchone()[0] or 0
    eventos = [dict(r) for r in con.execute("SELECT fecha, titulo, tipo FROM evento WHERE producto=? AND fecha BETWEEN ? AND ? "
                                            "ORDER BY fecha DESC", (p, a, b))]
    por_dia_abierto = (q + qc) / abiertos
    por_dia_ant = (q_ant + sum(v[2] for v in ant.values())) / abiertos_ant if abiertos_ant else None
    return {"unidades": round(q), "en_combos": round(qc), "venta": round(venta), "ganancia": ganancia, "costo": costo,
            "precio_prom": round(venta / q) if q else None, "por_dia": round(por_dia_abierto, 1),
            "cambio": round(100 * (por_dia_abierto / por_dia_ant - 1)) if por_dia_ant else None,
            "anterior": (pa, pb), "lugar": lugar, "grafico": grafico, "semana": semana, "combos": combos,
            "merma": round(merma), "merma_valor": round(merma * costo) if costo and merma else 0,
            "eventos": eventos, "abiertos": abiertos}
