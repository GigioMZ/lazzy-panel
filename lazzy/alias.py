"""Unir dos nombres del mismo producto (por ejemplo «Filtrados (V60, Chemex…)» y «Filtrado»).
El historial del nombre viejo pasa al nuevo, y los reportes que lleguen después con el nombre viejo se traducen solos."""


def mapa(con):
    return {r[0]: r[1] for r in con.execute("SELECT viejo, nuevo FROM producto_alias")}


def nombre(con, p, m=None):
    m = mapa(con) if m is None else m
    return m.get(p, p)


def unir(con, viejo, nuevo):
    viejo, nuevo = viejo.strip(), nuevo.strip()
    if not viejo or not nuevo or viejo == nuevo:
        return 0
    con.execute("INSERT OR REPLACE INTO producto_alias VALUES (?,?)", (viejo, nuevo))
    con.execute("UPDATE producto_alias SET nuevo=? WHERE nuevo=?", (nuevo, viejo))       # cadenas a→b→c
    n = 0
    for r in con.execute("SELECT * FROM venta_producto WHERE producto=?", (viejo,)).fetchall():
        ya = con.execute("SELECT cantidad, bruto FROM venta_producto WHERE fecha=? AND categoria=? AND producto=?",
                         (r["fecha"], r["categoria"], nuevo)).fetchone()
        if ya:
            con.execute("UPDATE venta_producto SET cantidad=?, bruto=? WHERE fecha=? AND categoria=? AND producto=?",
                        (ya["cantidad"] + r["cantidad"], ya["bruto"] + r["bruto"], r["fecha"], r["categoria"], nuevo))
        else:
            con.execute("INSERT INTO venta_producto VALUES (?,?,?,?,?)", (r["fecha"], r["categoria"], nuevo, r["cantidad"], r["bruto"]))
        n += 1
    con.execute("DELETE FROM venta_producto WHERE producto=?", (viejo,))
    # costo y receta: se queda el del nuevo; si el nuevo no tenía, hereda el del viejo
    for t in ("producto_costo", "producto_manual", "producto_stock"):
        if con.execute(f"SELECT 1 FROM {t} WHERE producto=?", (nuevo,)).fetchone():
            con.execute(f"DELETE FROM {t} WHERE producto=?", (viejo,))
        else:
            con.execute(f"UPDATE {t} SET producto=? WHERE producto=?", (nuevo, viejo))
    if con.execute("SELECT 1 FROM receta WHERE producto=?", (nuevo,)).fetchone():
        con.execute("DELETE FROM receta WHERE producto=?", (viejo,))
    else:
        con.execute("UPDATE receta SET producto=? WHERE producto=?", (nuevo, viejo))
    con.execute("UPDATE OR IGNORE producto_costo_hist SET producto=? WHERE producto=?", (nuevo, viejo))
    con.execute("DELETE FROM producto_costo_hist WHERE producto=?", (viejo,))
    for t in ("stock_entrada", "vitrina", "evento"):
        con.execute(f"UPDATE {t} SET producto=? WHERE producto=?", (nuevo, viejo))
    con.execute("UPDATE OR IGNORE stock_conteo SET producto=? WHERE producto=?", (nuevo, viejo))
    con.execute("DELETE FROM stock_conteo WHERE producto=?", (viejo,))
    con.execute("UPDATE vinculo SET destino=? WHERE tipo='producto' AND destino=?", (nuevo, viejo))
    con.commit()
    return n
