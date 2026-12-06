"""Arreglos de diciembre: una sola ganancia, stock en ZIP, qué subir y cada cuánto, F29 por vencer, menú nuevo."""
import io
import zipfile
from datetime import date

import openpyxl

from lazzy import finance as F
from lazzy import iva as IVA
from lazzy import tablero as T
from lazzy.db import connect
from test_web import client, login


def test_mes_cerrado_da_la_misma_ganancia_que_el_estado_de_resultados():
    con = connect(":memory:")
    for d in ("2026-11-02", "2026-11-03", "2026-11-20"):
        con.execute("INSERT INTO venta_hora VALUES (?,10,119000,10)", (d,))
        con.execute("INSERT INTO venta_medio_pago VALUES (?,'Tarj. Débito',119000,10)", (d,))
        con.execute("INSERT INTO venta_producto VALUES (?,'Café','Latte',20,119000)", (d,))
    con.execute("INSERT INTO producto_costo VALUES ('Latte',1500,'f',NULL)")
    con.execute("INSERT INTO costo_fijo(nombre,categoria,monto,desde) VALUES ('s','remuneraciones',300000,'2026-01')")
    con.commit()
    cfg = F.load_cfg(con)
    r = T.resultado(con, cfg, date(2026, 11, 1), date(2026, 11, 30), hoy="2026-12")
    p = F.pnl_mes(con, "2026-11", cfg)
    assert r["mes_cerrado"] and r["ganancia"] == p["resultado_operacional"] and r["costo_venta"] == p["costo_venta"]
    assert r["gasto_total"] == r["neto"] - r["ganancia"]
    # una semana suelta es estimada
    assert not T.resultado(con, cfg, date(2026, 11, 2), date(2026, 11, 8), hoy="2026-12")["mes_cerrado"]


def test_f29_por_vencer_a_comienzos_de_mes():
    con = connect(":memory:")
    con.execute("INSERT INTO venta_hora VALUES ('2026-11-10',10,1190000,10)")
    con.commit()
    ap = IVA.apartar(con, F.load_cfg(con), date(2026, 12, 5))
    assert ap["vencer"]["periodo"] == "2026-11" and ap["vencer"]["pago"] == date(2026, 12, 21) and ap["vencer"]["monto"] > 0
    assert IVA.apartar(con, F.load_cfg(con), date(2026, 12, 22))["vencer"] is None


def _stock_zip():
    wb = openpyxl.Workbook()
    ws = wb.active
    ws.title = "Productos"
    ws.append(["Nombre", "Stock", "Stock Mínimo"])
    ws.append(["Brownies", 16, 4])
    ws.append(["Carrot Cake", 22, 4])
    x = io.BytesIO()
    wb.save(x)
    z = io.BytesIO()
    with zipfile.ZipFile(z, "w") as f:
        f.writestr("stock.xlsx", x.getvalue())
    return z.getvalue()


def test_stock_de_fudo_en_zip_pasa_a_la_vista_previa(tmp_path):
    c, con = client(tmp_path)
    tok = login(c)
    r = c.post("/cargar", data={"csrf": tok}, files={"archivos": ("stock.zip", _stock_zip(), "application/zip")})
    assert r.status_code == 303
    t = c.get("/cargar").text
    assert "Stock de 2 productos" in t and "Facturas leídas" not in t
    tokp = __import__("re").search(r'name="token" value="(\w+)"', t).group(1)
    c.post("/cargar/confirmar", data={"csrf": tok, "token": tokp, "accion": "guardar"})
    assert con.execute("SELECT COUNT(*) FROM stock_conteo WHERE origen='archivo'").fetchone()[0] == 2
    t = c.get("/cargar").text
    assert "Qué subir y cada cuánto" in t and "Stock de FUDO" in t and "Cada lunes" in t


def test_vistas_nuevas_y_producto_sin_nombre(tmp_path):
    c, con = client(tmp_path)
    login(c)
    con.execute("INSERT INTO venta_producto VALUES ('2026-10-01','Otros','-',2,1000)")
    con.commit()
    from lazzy.db import _m14
    _m14(con)
    assert not con.execute("SELECT 1 FROM venta_producto WHERE producto='-'").fetchone()
    for u in ("/ventas", "/ventas?v=ideas", "/productos?v=precios", "/productos?v=combos", "/simulador", "/?p=m2026-10", "/?p=mes_pasado", "/turnos?p=m2026-10"):
        assert c.get(u).status_code == 200, u
    t = c.get("/").text
    assert "¿Cuánto vendimos?" in t and "¿Cuánto ganamos?" in t and "gastaste" in t


def test_un_mes_se_compara_con_el_mes_anterior_completo():
    assert T.anterior(date(2026, 11, 1), date(2026, 11, 30)) == (date(2026, 10, 1), date(2026, 10, 31))
    assert T.anterior(date(2026, 3, 1), date(2026, 3, 31)) == (date(2026, 2, 1), date(2026, 2, 28))


def test_vitrina_en_pausa_no_aparece_en_menu_ni_rutina(tmp_path):
    from lazzy import ayuda as AY
    c, con = client(tmp_path)
    login(c)
    assert "?v=vitrina" not in c.get("/stock").text
    assert not any("vitrina" in x["corto"] for x in AY.rutina(con))


def test_varias_bolsas_al_mismo_producto_promedian():
    from lazzy import proveedores as PV
    con = connect(":memory:")
    con.execute("INSERT INTO compra(periodo,tipo_doc,rut,razon_social,folio,fecha_doc,exento,neto,iva_rec,iva_no_rec,total,origen) VALUES ('2026-11',33,'1-9','GFV',279,'2026-11-26',0,125600,0,0,0,'bot')")
    for n, d, q, p in ((1, "HUILA 250", 8, 8500), (2, "KANTUTANI 250", 4, 8600), (3, "CAJAMARCA 250", 8, 7200)):
        con.execute("INSERT INTO factura_linea(tipo_doc,rut,folio,n,descripcion,cantidad,precio_neto,total_neto) VALUES (33,'1-9',279,?,?,?,?,?)", (n, d, q, p, q * p))
    con.commit()
    for d in ("HUILA 250", "KANTUTANI 250", "CAJAMARCA 250"):
        PV.vincular(con, "1-9", d, "producto", "Café en grano Premium")
    c = con.execute("SELECT costo FROM producto_costo WHERE producto='Café en grano Premium'").fetchone()[0]
    assert c == round((8 * 8500 + 4 * 8600 + 8 * 7200) / 20)


def test_rut_valido_y_factura_con_rut_mal_leido():
    from lazzy.captura import rut_valido, rut_por_nombre
    assert rut_valido("77633271-2") and rut_valido("77540504-K") and not rut_valido("K")
    con = connect(":memory:")
    con.execute("INSERT INTO compra(periodo,tipo_doc,rut,razon_social,folio,fecha_doc,exento,neto,iva_rec,iva_no_rec,total,origen) "
                "VALUES ('2026-11',33,'77633271-2','RIVERA LÓPEZ Y COMPAÑIA LIMITADA',773,'2026-11-27',0,1,0,0,1,'bot')")
    assert rut_por_nombre(con, "RIVERA LOPEZ Y COMPAÑIA LIMITADA") == "77633271-2"


def test_unir_productos_pasa_el_historial():
    from lazzy import alias as AL
    con = connect(":memory:")
    con.execute("INSERT INTO venta_producto VALUES ('2026-10-01','Café','Filtrados (V60)',2,7000)")
    con.execute("INSERT INTO venta_producto VALUES ('2026-10-01','Café','Filtrado',3,11000)")
    con.execute("INSERT INTO venta_producto VALUES ('2026-10-02','Café','Filtrados (V60)',1,3500)")
    con.commit()
    assert AL.unir(con, "Filtrados (V60)", "Filtrado") == 2
    q = con.execute("SELECT SUM(cantidad), COUNT(*) FROM venta_producto WHERE producto='Filtrado'").fetchone()
    assert q[0] == 6 and q[1] == 2
    assert not con.execute("SELECT 1 FROM venta_producto WHERE producto='Filtrados (V60)'").fetchone()
    assert AL.nombre(con, "Filtrados (V60)") == "Filtrado"



def test_merma_espera_las_ventas_del_periodo_contado():
    """Un stock que refleja días sin ventas cargadas no genera merma hasta que lleguen esas ventas."""
    from lazzy import stock as ST
    con = connect(":memory:")
    ins = lambda d, q: con.execute("INSERT INTO venta_producto VALUES (?,'Pastelería','Brownie',?,?)", (d, q, q * 2000))
    ins("2026-11-30", 2)
    con.execute("INSERT INTO producto_costo VALUES ('Brownie',1000,'manual',NULL)")
    ST.guardar(con, [{"producto": "Brownie", "cantidad": 10}], fecha="2026-11-29", corte="2026-11-29")
    ST.guardar(con, [{"producto": "Brownie", "cantidad": 3}], fecha="2026-12-05", corte="2026-12-05")
    cfg = F.load_cfg(con)
    assert ST.falta_ventas(con) == "2026-12-05" and ST.merma_mes(con, "2026-12", cfg) == 0
    for d in ("2026-12-01", "2026-12-02", "2026-12-03", "2026-12-05"):
        ins(d, 1)
    assert ST.falta_ventas(con) is None
    assert ST.merma_mes(con, "2026-12", cfg) == 1000      # esperado 10-2-4 = 4, contado 3
    # el domingo cerrado no deja la merma pendiente
    assert not ST._faltan_dias("2026-12-05", "2026-12-06") and ST._faltan_dias("2026-12-05", "2026-12-07")


def test_merma_compensa_productos_del_mismo_proveedor_y_recupera_despues():
    from lazzy import stock as ST
    con = connect(":memory:")
    for p in ("Vegansito", "Barra"):
        con.execute("INSERT INTO producto_costo VALUES (?,1000,'manual',NULL)", (p,))
        con.execute("INSERT INTO vinculo VALUES ('9-9',?,'producto',?,1)", (p.lower(), p))
    con.execute("INSERT INTO vinculo VALUES ('8-8','galleta','producto','Galleta',1)")
    con.execute("INSERT INTO producto_costo VALUES ('Galleta',1000,'manual',NULL)")
    con.execute("INSERT INTO venta_producto VALUES ('2026-12-20','Pastelería','Galleta',1,2000)")
    conteo = lambda f, v, b, g: ST.guardar(con, [{"producto": "Vegansito", "cantidad": v}, {"producto": "Barra", "cantidad": b},
                                                 {"producto": "Galleta", "cantidad": g}], fecha=f, corte=f)
    conteo("2026-11-01", 10, 10, 5)
    conteo("2026-11-20", 7, 13, 5)      # se cruzaron 3 y 3: no es merma
    conteo("2026-11-27", 4, 13, 5)      # faltan 3 vegansitos
    conteo("2026-12-04", 6, 13, 5)      # aparecen 2: se recuperan
    cfg = F.load_cfg(con)
    assert ST.merma_mes(con, "2026-11", cfg) == 3000
    assert ST.merma_mes(con, "2026-12", cfg) == -2000
