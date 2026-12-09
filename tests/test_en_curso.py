from datetime import date, datetime, timedelta

from lazzy import en_curso as EC
from lazzy import fudo_api as FA
from lazzy import gastos as GS
from lazzy.db import connect

HOY = date(2026, 12, 8)      # martes


def venta(con, i, dia, hh, mm, total, prod="Latte"):
    ts = f"{dia}T{hh:02d}:{mm:02d}:00-03:00"
    con.execute("INSERT INTO fudo_venta(id,creado,cerrado,fecha,hora,estado,tipo,total) VALUES (?,?,?,?,?,'CLOSED','EAT-IN',?)",
                (i, ts, ts, dia, hh, total))
    con.execute("INSERT INTO fudo_item(id,venta_id,producto,cantidad,precio,cancelado,padre_id) VALUES (?,?,?,1,?,0,NULL)", (i, i, prod, total))


def base():
    con = connect(":memory:")
    i = 1
    for k in range(1, 5):                       # 4 martes anteriores: 10.000 a las 10 y 30.000 a las 18
        d = (HOY - timedelta(days=7 * k)).isoformat()
        venta(con, i, d, 10, 0, 30000); venta(con, i + 1, d, 18, 0, 30000); i += 2
    venta(con, 100, HOY.isoformat(), 9, 30, 4000, "Cappuccino")
    con.execute("DELETE FROM turno")
    con.execute("INSERT INTO turno(persona,dia,desde,hasta,en_resultado) VALUES ('Javi',1,'09:00','16:30',1),('Tupaj',1,'16:30','21:30',0)")
    FA._marcar(con, "fudo_oficial", "2026-12-08T01:55")
    FA._marcar(con, "fudo_ultimo", "2026-12-08T13:00:00")
    con.commit()
    FA.aplicar(con, (HOY - timedelta(days=28)).isoformat(), HOY.isoformat())
    return con


def test_venta_hoy_contra_dia_normal():
    con = base()
    v = EC.venta_hoy(con, datetime(2026, 12, 8, 13, 0))
    assert v["total"] == 4000 and v["normal"] == 30000 and v["normal_dia"] == 60000 and v["proyeccion"] == 8000
    assert v["turnos"] == {"Javi": 4000} and v["top"] == [("Cappuccino", 1)]
    assert "temprano para comparar" in EC.texto_venta(con, datetime(2026, 12, 8, 13, 0))    # 1 venta: el % engaña
    venta(con, 101, HOY.isoformat(), 11, 0, 1000); venta(con, 102, HOY.isoformat(), 12, 0, 1000)
    t = EC.texto_venta(con, datetime(2026, 12, 8, 13, 0))
    assert "80% abajo" in t and "Javi" in t and "en 3 ventas" in t
    con.execute("INSERT INTO calendario(fecha,nombre,tipo,origen,creado) VALUES ('2026-12-08','Inmaculada Concepción','feriado','x','x')")
    assert "hoy es Inmaculada Concepción" in EC.texto_venta(con, datetime(2026, 12, 8, 13, 0))


def test_dia_flojo_una_vez_por_corte():
    con = base()
    assert EC.dia_flojo(con, datetime(2026, 12, 8, 12, 0)) is None          # no es hora de corte
    t = EC.dia_flojo(con, datetime(2026, 12, 8, 13, 5))
    assert t and "flojo" in t
    assert EC.dia_flojo(con, datetime(2026, 12, 8, 13, 20)) is None          # ya avisó


def test_turnos_venta_por_venta_y_horas_producto():
    con = base()
    tur = GS.analisis_turnos(con, HOY - timedelta(days=28), HOY)
    p = {x["persona"]: x["venta"] for x in tur["personas"]}
    assert p == {"Javi": 124000, "Tupaj": 120000}
    hp = EC.horas_producto(con, (HOY - timedelta(days=28)).isoformat(), HOY.isoformat())
    assert hp["horas"] == [9, 10, 18] and hp["filas"][0]["producto"] == "Latte" and hp["filas"][0]["pico"] == 10


def test_ahora_datos_y_alertas_del_dia():
    con = base()
    a = EC.ahora_datos(con, datetime(2026, 12, 8, 13, 0))
    assert a["venta"]["total"] == 4000 and a["salud"]["fudo_min"] == 0 and "preguntas" in a["salud"]
    # FUDO caído más de 1 hora en horario de atención: un aviso, y otro cuando vuelve
    t = EC.fudo_caido(con, datetime(2026, 12, 8, 14, 30))
    assert t and "no se conecta desde las 13:00" in t and EC.fudo_caido(con, datetime(2026, 12, 8, 14, 45)) is None
    FA._marcar(con, "fudo_ultimo", "2026-12-08T14:50:00")
    assert "volvió" in EC.fudo_caido(con, datetime(2026, 12, 8, 14, 55))


def test_precio_del_catalogo_y_cambio_detectado():
    from lazzy import finance as F
    con = base()
    con.execute("INSERT INTO fudo_producto(id,nombre,precio,activo) VALUES (1,'Latte',3490,1)")
    assert F.precio_carta(con, "Latte") == 3490
    FA.precio_cambiado(con, [("Latte", 3490, 3790)], datetime(2026, 12, 8, 11, 5))
    ev = con.execute("SELECT * FROM evento WHERE tipo='precio'").fetchone()
    assert ev["producto"] == "Latte" and ev["fecha"] == "2026-12-08" and "3.790" in ev["titulo"]
    n = con.execute("SELECT texto, para FROM notificacion ORDER BY id DESC").fetchone()
    assert n["para"] == "guille" and "Cambió el precio en FUDO" in n["texto"]
