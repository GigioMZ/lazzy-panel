from datetime import date, datetime

from lazzy import finance as F
from lazzy import fudo_api as FA
from lazzy import stock as ST
from lazzy.db import connect

RUT = "76.111.111-1"


def base():
    con = connect(":memory:")
    ST.guardar(con, [{"producto": "Vegansito", "cantidad": 5, "minimo": 2}, {"producto": "Barra Chocolate Frambuesa", "cantidad": 3, "minimo": 2}],
               fecha="2026-12-07", corte="2026-12-06")
    con.execute("INSERT INTO compra(periodo,tipo_doc,rut,razon_social,folio,fecha_doc,exento,neto,iva_rec,iva_no_rec,total,origen,creado) "
                "VALUES ('2026-12',33,?,'Vegansito SpA',10,'2026-12-05',0,59400,0,0,0,'bot','2026-12-08T11:00:00')", (RUT,))
    con.execute("INSERT INTO factura_linea(tipo_doc,rut,folio,n,descripcion,texto,cantidad,precio_neto,total_neto) "
                "VALUES (33,?,10,1,'barras veganas','BARRAS VEGANAS',36,1650,59400)", (RUT,))
    con.execute("INSERT INTO vinculo VALUES (?, 'barras veganas', 'producto', 'Vegansito', 1)", (RUT,))
    con.commit()
    return con


def test_linea_mixta_pregunta_y_reparte():
    con = base()
    con.execute("INSERT INTO vinculo_mixto VALUES (?, 'barras veganas', 'Vegansito|Barra Chocolate Frambuesa')", (RUT,))
    d = ST.dudas_factura(con, 33, RUT, 10)
    assert d[0]["tipo"] == "mixta" and d[0]["opciones"] == ["Vegansito", "Barra Chocolate Frambuesa"]
    est = {x["producto"]: x["esperado"] for x in ST.estado(con, F.load_cfg(con), date(2026, 12, 8))}
    assert est == {"Vegansito": 41, "Barra Chocolate Frambuesa": 3}            # sin reparto queda en el principal
    ST.resolver_linea(con, 33, RUT, 10, "barras veganas", 36, [("Vegansito", 24), ("Barra Chocolate Frambuesa", 12)])
    est = {x["producto"]: x["esperado"] for x in ST.estado(con, F.load_cfg(con), date(2026, 12, 8))}
    assert est == {"Vegansito": 29, "Barra Chocolate Frambuesa": 15} and not ST.dudas_factura(con, 33, RUT, 10)


def test_linea_nueva_se_vincula_con_unidades():
    con = base()
    con.execute("DELETE FROM vinculo")
    assert not ST.dudas_factura(con, 33, RUT, 10)                                 # proveedor desconocido sin categoría
    d = ST.dudas_factura(con, 33, RUT, 10, "pasteleria")
    assert d[0]["tipo"] == "nueva"
    ST.resolver_linea(con, 33, RUT, 10, "barras veganas", 36, [("Vegansito", 36)])
    assert tuple(con.execute("SELECT destino, divisor FROM vinculo").fetchone()) == ("Vegansito", 1)
    ST.sin_stock(con, RUT, "otra cosa")


def test_stock_diario_de_fudo_avisa_si_no_calza():
    con = base()
    con.execute("INSERT INTO fudo_producto(id,nombre,stock,stock_min,control_stock,activo) VALUES (1,'Vegansito',38,2,1,1),(2,'Barra Chocolate Frambuesa',3,2,1,1)")
    con.execute("INSERT INTO venta_producto VALUES ('2026-12-08','Pasteleria','Vegansito',2,5980)")
    con.commit()
    assert FA.stock_diario(con, datetime(2026, 12, 9, 10)) is None                 # ya abrió: no se toma
    r = FA.stock_diario(con, datetime(2026, 12, 9, 6))
    # panel: 5 + 36 (la línea vinculada entera a Vegansito) - 2 = 39; FUDO 38 → aviso
    assert r["corte"] == "2026-12-08" and r["diferencias"] == [("Vegansito", 39, 38)]
    assert "no calza" in con.execute("SELECT texto FROM notificacion").fetchone()[0]
    assert FA.stock_diario(con, datetime(2026, 12, 9, 7)) is None                  # una vez al día
    est = {x["producto"]: x["esperado"] for x in ST.estado(con, F.load_cfg(con), date(2026, 12, 9))}
    assert est["Vegansito"] == 38                                                  # parte de lo que dice FUDO


def test_ventas_de_hoy_descuentan_stock_y_vitrina():
    from lazzy import vitrina as VT
    con = base()
    con.execute("DELETE FROM vinculo")
    con.execute("INSERT INTO venta_producto VALUES ('2026-12-07','Pasteleria','Vegansito',1,2990)")
    con.execute("INSERT INTO fudo_venta(id,creado,cerrado,fecha,hora,estado,total) VALUES (1,'2026-12-08T10:00:00-03:00','2026-12-08T10:05:00-03:00','2026-12-08',10,'CLOSED',5980)")
    con.execute("INSERT INTO fudo_item(id,venta_id,producto,cantidad,precio,cancelado,padre_id) VALUES (1,1,'Vegansito',2,5980,0,NULL)")
    con.commit()
    est = {x["producto"]: x["esperado"] for x in ST.estado(con, F.load_cfg(con), date(2026, 12, 8))}
    assert est["Vegansito"] == 5 - 1 - 2
    VT.registrar(con, "Vegansito", 4, fecha="2026-12-08")
    lote = VT.estado(con, date(2026, 12, 8), con_hoy=True)[0]
    assert lote["quedan"] == 2 and not lote["estimado"]


def test_combo_descuenta_lo_que_trae_dentro():
    con = connect(":memory:")
    ST.guardar(con, [{"producto": "Ciabatta Salame Queso", "cantidad": 5, "minimo": 0}, {"producto": "Ciabatta Jamon queso", "cantidad": 5, "minimo": 0}],
               fecha="2026-12-07", corte="2026-12-07")
    con.execute("INSERT INTO fudo_venta(id,creado,cerrado,fecha,hora,estado,total) VALUES (1,'2026-12-08T10:00:00-03:00','2026-12-08T10:05:00-03:00','2026-12-08',10,'CLOSED',4990)")
    con.execute("INSERT INTO fudo_item(id,venta_id,producto,cantidad,precio,cancelado,padre_id) VALUES (1,1,'Cappu + Sandwich',1,4990,0,NULL),"
                "(-2,1,'Ciabatta Salame Queso',1,0,0,1),(-3,1,'Cappuccino',1,0,0,1)")
    con.commit()
    est = {x["producto"]: x["esperado"] for x in ST.estado(con, F.load_cfg(con), date(2026, 12, 8))}
    assert est == {"Ciabatta Salame Queso": 4, "Ciabatta Jamon queso": 5}


def test_nombres_con_plural_y_tipeo_y_motivo_de_merma():
    con = base()
    assert ST.buscar(con, "vengasito") == "Vegansito" and ST.buscar(con, "barras chocolate frambuesa") == "Barra Chocolate Frambuesa"
    r = ST.parsear_stock(con, "regalamos 1 vegansito")
    assert r["items"] == [("Vegansito", 1.0)] and r["motivo"] == "regalo"
    assert ST.buscar(con, "veganzitto") == "Vegansito" and ST._items(con, "2 vegan sito")["sugerencias"][0][1] == "Vegansito"


def test_vitrina_agrupa_tandas_del_mismo_dia():
    from lazzy import vitrina as VT
    con = base()
    VT.registrar(con, "Vegansito", 2, fecha="2026-12-08")
    VT.registrar(con, "Vegansito", 3, fecha="2026-12-08")
    lotes = VT.estado(con, date(2026, 12, 8))
    assert len(lotes) == 1 and lotes[0]["sacados"] == 5
    assert VT.por_dia(lotes)[0][2] == [("Vegansito", 5, False)]


def test_vitrina_por_producto_con_tandas_de_dias_distintos(monkeypatch):
    from lazzy import vitrina as VT, bot as B
    con = base()
    VT.registrar(con, "Vegansito", 2, fecha=(date.today() - __import__("datetime").timedelta(days=1)).isoformat())
    VT.registrar(con, "Vegansito", 3, fecha=date.today().isoformat())
    t = B.texto_vitrina(con)
    assert "• Vegansito: " in t and "3 hasta el" in t and t.count("Vegansito") == 2
