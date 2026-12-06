"""Calendario, clima, efecto de un evento y bitácora."""
from datetime import date

from lazzy import contexto as K
from lazzy.db import connect
from test_web import client, login


class FakeHTTP:
    def __init__(self):
        self.urls = []

    def get(self, url, **kw):
        self.urls.append(url)
        class R:
            def __init__(s, j): s._j = j
            def json(s): return s._j
        if "nager" in url:
            y = url.split("/")[-2]
            return R([{"date": f"{y}-12-08", "localName": "Inmaculada Concepción", "name": "x", "counties": None},
                      {"date": f"{y}-06-07", "localName": "Asalto y Toma del Morro de Arica", "name": "x", "counties": ["CL-AP"]}])
        return R({"daily": {"time": ["2026-12-05", "2026-12-07"], "temperature_2m_max": [29.1, 31.0], "temperature_2m_min": [12, 13],
                            "precipitation_sum": [0, 2.5], "weather_code": [0, 61]}})


def test_actualizar_carga_clima_y_feriados_nacionales_una_vez_al_dia():
    con = connect(":memory:")
    h = FakeHTTP()
    r = K.actualizar(con, date(2026, 12, 6), http=h)
    assert r["clima"] == 2 and r["feriados"] == 2 and not r["errores"]
    c = K.clima(con, date(2026, 12, 1), date(2026, 12, 10))
    assert c["2026-12-05"]["fuente"] == "real" and c["2026-12-07"]["fuente"] == "pronostico"
    assert not any("Arica" in e["nombre"] for e in K.eventos(con, date(2026, 1, 1), date(2027, 12, 31)))
    assert not K.actualizar(con, date(2026, 12, 6), http=h)["hecho"]


def test_efecto_compara_con_los_mismos_dias_sin_eventos():
    con = connect(":memory:")
    for f, b in (("2026-11-13", 150000), ("2026-11-20", 170000), ("2026-11-27", 160000), ("2026-12-04", 999999), ("2026-12-11", 240000)):
        con.execute("INSERT INTO venta_hora VALUES (?,12,?,20)", (f, b))
        con.execute("INSERT INTO venta_producto VALUES (?,'Café','Filtrado',?,0)", (f, 10 if f == "2026-12-11" else 2))
    K.agregar(con, "2026-12-04", "Evento raro", "propio")      # no entra en la base
    ef = K.efecto(con, "2026-12-11", "filtrad")
    assert ef["base"] == 160000 and ef["dif_pct"] == 50 and ef["unidades"] == 10 and ef["base_unidades"] == 2 and ef["n_base"] == 3
    assert K.efecto(con, "2026-12-18") is None


def test_bitacora_y_paginas(tmp_path):
    con = connect(":memory:")
    i = K.anotar(con, "Subir chai a $3.990", quien="guille", revisar="2026-12-01")
    assert K.por_revisar(con, date(2026, 12, 6))[0]["id"] == i
    c, _ = client(tmp_path)
    csrf = login(c)
    assert c.post("/bitacora", data={"csrf": csrf, "que": "Probar cold brew tónico", "fecha": "2026-12-06"}).status_code == 303
    assert "Probar cold brew tónico" in c.get("/bitacora").text and "sin delivery" in c.get("/bitacora").text
    assert c.post("/calendario", data={"csrf": csrf, "fecha": "2027-01-15", "nombre": "Lanzamiento verano", "tipo": "propio"}).status_code == 303
    r = c.get("/calendario")
    assert r.status_code == 200 and "Aniversario Lazzy (2026)" in r.text


def test_bot_anota():
    from lazzy.bot import ANOTA
    assert ANOTA.match("anota: sube el chai") and ANOTA.match("Anotar sube el chai") and not ANOTA.match("anotaciones")
    assert ANOTA.sub("", "anota: sube el chai") == "sube el chai"


def test_ficha_editable_y_en_el_contexto(tmp_path):
    c, con = client(tmp_path)
    csrf = login(c)
    assert "Vicuña Mackenna Oriente 6510" in c.get("/ficha").text
    c.post("/ficha", data={"csrf": csrf, "texto": "Ficha corta de prueba"})
    from lazzy import preguntas as P
    assert "Ficha corta de prueba" in P.contexto(con)
