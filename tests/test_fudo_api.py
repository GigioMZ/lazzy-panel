"""API de FUDO: autenticación, páginas, espera ante 429, guardado de ventas JSON:API y comparación con los Excel."""
from datetime import date, datetime

from lazzy import fudo_api as FA
from lazzy.db import connect


class R:
    def __init__(self, j, status=200, headers=None):
        self._j, self.status_code, self.headers, self.text = j, status, headers or {}, str(j)

    def json(self):
        return self._j


VENTA = {"id": "77", "type": "Sale", "attributes": {"createdAt": "2026-12-07T14:00:00Z", "closedAt": "2026-12-07T14:20:00Z",
                                                     "saleState": "CLOSED", "saleType": "EAT-IN", "total": 7480, "people": 2},
         "relationships": {"items": {"data": [{"type": "Item", "id": "1"}, {"type": "Item", "id": "2"}]},
                           "payments": {"data": [{"type": "Payment", "id": "9"}]},
                           "discounts": {"data": [{"type": "Discount", "id": "5"}]}, "customer": {"data": None}}}
INCL = [{"type": "Item", "id": "1", "attributes": {"quantity": 1, "price": 3490, "canceled": False},
         "relationships": {"product": {"data": {"type": "Product", "id": "100"}}}},
        {"type": "Item", "id": "2", "attributes": {"quantity": 1, "price": 3990, "canceled": False},
         "relationships": {"product": {"data": {"type": "Product", "id": "101"}}}},
        {"type": "Product", "id": "100", "attributes": {"name": "Latte"}, "relationships": {"productCategory": {"data": {"type": "ProductCategory", "id": "3"}}}},
        {"type": "Product", "id": "101", "attributes": {"name": "Filtrado"}, "relationships": {"productCategory": {"data": {"type": "ProductCategory", "id": "3"}}}},
        {"type": "ProductCategory", "id": "3", "attributes": {"name": "Café"}},
        {"type": "Payment", "id": "9", "attributes": {"amount": 7480}, "relationships": {"paymentMethod": {"data": {"type": "PaymentMethod", "id": "2"}}}},
        {"type": "PaymentMethod", "id": "2", "attributes": {"name": "Tarjeta de débito"}},
        {"type": "Discount", "id": "5", "attributes": {"amount": 0, "percentage": None},
         "relationships": {"item": {"data": {"type": "Item", "id": "1"}}}}]


class FakeHTTP:
    def __init__(self):
        self.gets, self.auths, self.n429 = [], 0, 1

    def post(self, url, **kw):
        self.auths += 1
        assert url == FA.AUTH and kw["json"] == {"apiKey": "k", "apiSecret": "s"}
        return R({"token": "tok", "exp": 9999999999})

    def get(self, url, params=None, **kw):
        assert kw["headers"]["Authorization"] == "Bearer tok"
        self.gets.append((url, dict(params or {})))
        if url.endswith("/sales") and self.n429:
            self.n429 -= 1
            return R({}, 429, {"Retry-After": "0"})
        if url.endswith("/sales"):
            pag = params.get("page[number]", 1)
            return R({"data": [VENTA] if pag == 1 else [], "included": INCL if pag == 1 else []})
        if url.endswith("/products"):
            return R({"data": [{"id": "100", "type": "Product", "attributes": {"name": "Latte", "price": 3490, "cost": 900, "stock": 0,
                                                                              "stockControl": False, "active": True}},
                               {"id": "200", "type": "Product", "attributes": {"name": "Brownies", "price": 1990, "cost": 1252, "stock": 14,
                                                                              "stockControl": True, "minStock": 4}}], "included": []})
        return R({"data": []})


def test_ventas_productos_y_comparacion(monkeypatch):
    monkeypatch.setattr(FA.time, "sleep", lambda s: None)
    con = connect(":memory:")
    con.execute("INSERT INTO venta_hora VALUES ('2026-12-07',11,7480,1)")
    http = FakeHTTP()
    cl = FA.Cliente("k", "s", http)
    n = FA.sincronizar_ventas(con, cl, date(2026, 12, 7), date(2026, 12, 7))
    assert n == 1 and http.auths == 1
    url, p = http.gets[-1]
    assert p["filter[closedAt]"] == "and(gte.2026-12-07T03:00:00Z,lt.2026-12-08T03:00:00Z)" and "items.product" in p["include"]
    v = con.execute("SELECT * FROM fudo_venta").fetchone()
    assert v["fecha"] == "2026-12-07" and v["hora"] == 11 and v["total"] == 7480          # 14:20 UTC = 11:20 en Chile
    its = con.execute("SELECT producto, categoria, precio FROM fudo_item ORDER BY id").fetchall()
    assert [tuple(r) for r in its] == [("Latte", "Café", 3490), ("Filtrado", "Café", 3990)]
    assert con.execute("SELECT medio FROM fudo_pago").fetchone()[0] == "Tarjeta de débito"
    assert con.execute("SELECT item_id FROM fudo_descuento").fetchone()[0] == 1
    FA.sincronizar_productos(con, cl, date(2026, 12, 7))
    assert con.execute("SELECT stock FROM fudo_stock_foto WHERE producto='Brownies'").fetchone()[0] == 14
    c = FA.comparar(con, hoy=date(2026, 12, 8))
    assert c[0]["fecha"] == "2026-12-07" and c[0]["dif"] == 0


def test_ciclo_carga_la_historia_de_a_un_mes(monkeypatch):
    monkeypatch.setattr(FA.time, "sleep", lambda s: None)
    con = connect(":memory:")
    con.execute("INSERT INTO venta_hora VALUES ('2026-10-01',11,1000,1)")
    cl = FA.Cliente("k", "s", FakeHTTP())
    ahora = datetime(2026, 12, 8, 10, 0, tzinfo=FA.ZONA)
    r = FA.ciclo(con, ahora, cl)
    assert r["productos"] == 2 and r["historico"][0] == "2026-11-04"
    FA.ciclo(con, ahora, cl)
    FA.ciclo(con, ahora, cl)
    assert FA.estado(con)["historico_hasta"] == "2026-10-01"
    r = FA.ciclo(con, ahora, cl)
    assert r["historico"] is None and r["productos"] is None              # productos: una vez por hora


def test_solo_lectura_y_credenciales_malas():
    class Mala:
        def post(self, url, **kw):
            return R({}, 401)
    try:
        FA.probar("k", "mala", Mala())
        assert False
    except FA.ErrorFudo as e:
        assert "no aceptó" in str(e)
    assert not hasattr(FA.Cliente, "post") and not hasattr(FA.Cliente, "patch")


def test_pagina_fudo(tmp_path, monkeypatch):
    from test_web import client, login
    c, con = client(tmp_path)
    csrf = login(c)
    r = c.get("/fudo")
    assert r.status_code == 200 and "API Pública General" in r.text and "Sin conectar" in r.text
    monkeypatch.setattr(FA, "probar", lambda k, s, http=None: {"ventas": True, "productos": True})
    monkeypatch.setenv("LAZZY_BOT_ENV", str(tmp_path / "bot.env"))
    c.post("/fudo", data={"csrf": csrf, "api_key": "k", "api_secret": "s"})
    r = c.get("/fudo")
    assert "Conectado" in r.text and "Excel contra API" in r.text


def test_derivar_y_aplicar(monkeypatch):
    monkeypatch.setattr(FA.time, "sleep", lambda s: None)
    con = connect(":memory:")
    http = FakeHTTP()
    http.n429 = 0
    FA.sincronizar_ventas(con, FA.Cliente("k", "s", http), date(2026, 12, 7), date(2026, 12, 7))
    con.execute("UPDATE fudo_venta SET total=7000")            # 480 de descuento
    FA.aplicar(con, "2026-12-07", "2026-12-07")
    assert con.execute("SELECT SUM(bruto) FROM venta_hora WHERE fecha='2026-12-07'").fetchone()[0] == 7000
    assert tuple(con.execute("SELECT bruto, tickets FROM venta_hora WHERE hora=11").fetchone()) == (7480, 1)
    assert tuple(con.execute("SELECT cantidad, bruto FROM venta_producto WHERE producto='Filtrado'").fetchone()) == (1, 3990)
    assert con.execute("SELECT bruto FROM venta_medio_pago").fetchone()[0] == 7480
    v = FA.verificar(con, "2026-12-07", "2026-12-07")
    assert v["productos"] == "2 de 2 iguales" and v["horas_cierre"].startswith("1 de 1")


def test_pasa_a_oficial_solo_si_calza(monkeypatch):
    monkeypatch.setattr(FA.time, "sleep", lambda s: None)
    from lazzy import ayuda as A, carga as C
    con = connect(":memory:")
    http = FakeHTTP()
    http.n429 = 0
    FA.sincronizar_ventas(con, FA.Cliente("k", "s", http), date(2026, 12, 7), date(2026, 12, 7))
    FA.aplicar(con, "2026-12-07", "2026-12-07")                       # «Excel» igual a la API
    con.execute("UPDATE venta_medio_pago SET bruto = bruto + 100")    # un Excel que no calza
    assert FA.pasar_a_oficial(con, "2026-12-01") is None and FA._param(con, "fudo_oficial_pendiente")
    con.execute("UPDATE venta_medio_pago SET bruto = bruto - 100")
    assert FA.pasar_a_oficial(con, "2026-12-01") and FA._param(con, "fudo_verificacion")
    FA._marcar(con, "fudo_ultimo", datetime.now().isoformat(timespec="seconds"))
    cortos = [r["corto"] for r in A.rutina(con)]
    assert "Revisar la conexión con FUDO" in cortos and "Subir ventas y productos de FUDO" not in cortos
    assert C.archivos(con)[0]["que"].startswith("Ventas, productos y stock")
    FA._marcar(con, "fudo_ultimo", "2026-01-01T00:00:00")             # API caída: vuelven los Excel
    assert "Subir ventas y productos de FUDO" in [r["corto"] for r in A.rutina(con)]


def test_stock_automatico():
    con = connect(":memory:")
    con.execute("INSERT INTO fudo_producto(id,nombre,stock,stock_min,control_stock,activo) VALUES (1,'Brownies',14,5,1,1),(2,'Latte',0,NULL,0,1)")
    assert FA.stock_automatico(con, datetime(2026, 12, 9, 10)) is None              # miércoles: nada
    r = FA.stock_automatico(con, datetime(2026, 12, 14, 7))                          # lunes
    assert r["corte"] == "2026-12-13" and con.execute("SELECT cantidad FROM stock_conteo WHERE producto='Brownies'").fetchone()[0] == 14
    assert FA.stock_automatico(con, datetime(2026, 12, 14, 9)) is None               # una vez
    assert FA.stock_automatico(con, datetime(2026, 12, 31, 22, 30))["corte"] == "2026-12-31"
