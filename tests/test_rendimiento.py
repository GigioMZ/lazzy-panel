from lazzy import rendimiento as RD
from lazzy.db import connect
from lazzy.finance import load_cfg


def _datos():
    con = connect(":memory:")
    for i, f in enumerate(["2026-10-05", "2026-10-06", "2026-10-12", "2026-11-02", "2026-11-03"]):
        con.execute("INSERT INTO venta_hora VALUES (?,10,100000,10)", (f,))
        con.execute("INSERT INTO venta_producto VALUES (?, 'Chocolate C/Leche', 'Chocolate Caliente', ?, ?)", (f, 2 + i, (2 + i) * 3990))
        con.execute("INSERT INTO venta_producto VALUES (?, 'Chocolate C/Leche', 'Mocca', 1, 3490)", (f,))
    con.execute("INSERT INTO venta_producto VALUES ('2026-11-03', 'Promos', 'Chocolate Caliente + Brownie', 3, 15000)")
    con.execute("INSERT INTO producto_costo(producto,costo,fuente) VALUES ('Chocolate Caliente',1200,'manual')")
    con.commit()
    return con


def test_rendimiento_de_un_producto():
    con = _datos()
    a, b, k = RD.periodo(con, "30")
    assert (a, b, k) == ("2026-10-05", "2026-11-03", "30")
    r = RD.producto(con, load_cfg(con), "Chocolate Caliente", a, b)
    assert (r["unidades"], r["en_combos"], r["venta"]) == (20, 3, 20 * 3990)
    assert r["ganancia"] == round(20 * 3990 / 1.19 - 20 * 1200)
    assert r["lugar"] == {"n": 1, "de": 2, "categoria": "Chocolate C/Leche"}
    assert r["combos"] == ["Chocolate Caliente + Brownie"] and r["precio_prom"] == 3990
    assert sum(r["grafico"]["solos"]) == 20 and sum(r["grafico"]["combos"]) == 3 and r["grafico"]["periodo"] == "semana"
    assert [d["dia"] for d in r["semana"]] == ["Lun", "Mar"]
    r = RD.producto(con, load_cfg(con), "Chocolate Caliente", *RD.periodo(con, "todo")[:2])
    assert r["unidades"] == 20


def test_pagina_de_producto_con_rendimiento(tmp_path):
    from test_web import client, login
    c, con = client(tmp_path)
    login(c)
    t = c.get("/receta?p=Latte&r=90").text
    assert "Cómo le ha ido" in t and "Unidades vendidas" in t and 'aria-pressed="true">3 meses' in t
    assert c.get("/receta?p=Latte&desde=2026-10-01&hasta=2026-10-31").status_code == 200
