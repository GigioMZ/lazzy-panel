"""Importa el 'Reporte de Ventas' de FUDO (xlsx). Reimportar es idempotente (upsert por fecha)."""
import openpyxl

SHEETS = {
    "Evolución de ventas": ("venta_hora", lambda r: (r[0].date().isoformat(), int(r[2]), round(r[3]), int(r[4]))),
    "Medios de pago": ("venta_medio_pago", lambda r: (r[0].date().isoformat(), str(r[1]).strip(), round(r[2]), int(r[3]))),
    "Origen de ventas": ("venta_origen", lambda r: (r[0].date().isoformat(), str(r[1]).strip(), round(r[2]), int(r[3]))),
}


def import_fudo_report(con, path):
    wb = openpyxl.load_workbook(path, read_only=True, data_only=True)
    counts = {}
    for sheet, (table, parse) in SHEETS.items():
        if sheet not in wb.sheetnames:
            raise ValueError(f"Falta la hoja '{sheet}' en {path}")
        rows = [parse(r) for r in list(wb[sheet].iter_rows(values_only=True))[1:] if r and r[0] is not None]
        if rows:   # el archivo manda en su rango de fechas: así desaparecen ventas anuladas después
            con.execute(f"DELETE FROM {table} WHERE fecha BETWEEN ? AND ?", (min(r[0] for r in rows), max(r[0] for r in rows)))
        con.executemany(f"INSERT OR REPLACE INTO {table} VALUES (?,?,?,?)", rows)
        counts[table] = len(rows)
    counts["descuentos"] = registrar_descuentos(con)
    con.commit()
    return counts


def registrar_descuentos(con, desde=None, hasta=None):
    """Lo vendido a precio de lista que no se cobró (tarjeta de fidelidad, vecinos) queda como una fila de la hora -1
    con monto negativo. Así toda suma de venta_hora es lo cobrado (igual a «Medios de pago» de FUDO) y las vistas
    por hora, que filtran hora >= 0, siguen mostrando la venta de lista."""
    q = ("SELECT h.fecha, h.b - m.b d FROM (SELECT fecha, SUM(bruto) b FROM venta_hora WHERE hora >= 0 GROUP BY fecha) h "
         "JOIN (SELECT fecha, SUM(bruto) b FROM venta_medio_pago GROUP BY fecha) m ON m.fecha = h.fecha")
    filas = [(f, d) for f, d in con.execute(q) if (desde is None or f >= desde) and (hasta is None or f <= hasta)]
    con.execute("DELETE FROM venta_hora WHERE hora = -1")
    con.executemany("INSERT INTO venta_hora VALUES (?, -1, ?, 0)", [(f, -d) for f, d in filas if d > 0])
    return sum(1 for _, d in filas if d > 0)


def import_fudo_productos(con, path):
    """Importa el 'Reporte de Productos' de FUDO (hoja Detalle: una fila por día y producto)."""
    wb = openpyxl.load_workbook(path, read_only=True, data_only=True)
    if "Detalle" not in wb.sheetnames:
        raise ValueError(f"Falta la hoja 'Detalle' en {path}")
    agg = {}
    try:
        from ..alias import mapa
        alias = mapa(con)
    except Exception:          # base sin la tabla de alias todavía
        alias = {}
    for r in list(wb["Detalle"].iter_rows(values_only=True))[1:]:
        if not r or r[0] is None:
            continue
        k = (r[0].date().isoformat(), str(r[1]).strip(), str(r[3]).strip())
        k = (k[0], k[1], alias.get(k[2], k[2]))
        if k[2] in ("", "-", "None"):      # filas sin nombre de producto: su venta queda en «Leches vegetales y adicionales»
            continue
        q, m = agg.get(k, (0, 0))
        agg[k] = (q + (r[4] or 0), m + (r[5] or 0))
    if agg:
        fechas = [k[0] for k in agg]
        con.execute("DELETE FROM venta_producto WHERE fecha BETWEEN ? AND ?", (min(fechas), max(fechas)))
    con.executemany("INSERT OR REPLACE INTO venta_producto VALUES (?,?,?,?,?)",
                    [(*k, q, round(m)) for k, (q, m) in agg.items()])
    con.commit()
    return {"venta_producto": len(agg)}
