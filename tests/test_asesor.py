"""El asesor: herramientas, SQL de solo lectura, costo y tope, propuestas, informe y bot."""
import json
from datetime import date, datetime

from lazzy import asesor as AS
from lazzy import bot_asesor as BA
from lazzy.db import connect


def base(tmp_path=None):
    con = connect(str(tmp_path / "a.db") if tmp_path else ":memory:")
    for f in ("2026-11-16", "2026-11-23", "2026-11-30"):
        con.execute("INSERT INTO venta_hora VALUES (?,12,119000,10)", (f,))
        con.execute("INSERT INTO venta_producto VALUES (?,'Café','Latte',30,104700)", (f,))
    con.execute("INSERT INTO producto_costo VALUES ('Latte',900,'receta',NULL)")
    con.execute("INSERT INTO telegram_chat VALUES (111,'Guille','guillermo','2026-11-01')")
    con.execute("INSERT INTO telegram_chat VALUES (222,'Javi','javi','2026-11-01')")
    con.commit()
    return con


class FakeAPI:
    """Primera vuelta pide herramientas; la segunda responde texto."""
    def __init__(self, vueltas):
        self.vueltas, self.cuerpos = list(vueltas), []

    def post(self, url, **kw):
        self.cuerpos.append(kw["json"])
        contenido = self.vueltas.pop(0)
        class R:
            status_code = 200
            def json(s):
                return {"content": contenido, "usage": {"input_tokens": 1000, "output_tokens": 200, "cache_read_input_tokens": 3000}}
        return R()


def test_sql_solo_lectura_y_tablas_prohibidas(tmp_path):
    con = base(tmp_path)
    assert AS.consultar(con, "SELECT SUM(bruto) FROM venta_hora")["filas"] == [[357000]]
    assert "error" in AS.consultar(con, "DELETE FROM venta_hora")
    assert "error" in AS.consultar(con, "SELECT 1; DROP TABLE venta_hora")
    assert "error" in AS.consultar(con, "SELECT * FROM usuario")
    assert "error" in AS.consultar(con, "WITH x AS (SELECT 1) INSERT INTO meta VALUES ('a','b',1)")
    assert con.execute("SELECT COUNT(*) FROM venta_hora").fetchone()[0] == 3


def test_pregunta_con_herramientas_propuesta_y_costo(monkeypatch):
    monkeypatch.setenv("ANTHROPIC_API_KEY", "x")
    con = base()
    api = FakeAPI([
        [{"type": "tool_use", "id": "t1", "name": "simular_precio", "input": {"producto": "latte", "precio_nuevo": 3790}},
         {"type": "tool_use", "id": "t2", "name": "proponer", "input": {"que": "Subir latte a $3.790", "por_que": "margen", "quien": "Guille",
                                                                        "impacto_mensual": 60000, "como_medir": "unidades", "revisar": "2027-01-10"}}],
        [{"type": "text", "text": "Conviene **subir** el latte."}]])
    r = AS.preguntar(con, "¿subo el latte?", chat_id=111, usuario="guillermo", http=api, hoy=date(2026, 12, 6))
    assert r["texto"] == "Conviene subir el latte." and len(r["propuestas"]) == 1
    sim = json.loads(api.cuerpos[1]["messages"][-1]["content"][0]["content"])
    assert sim["producto"] == "Latte" and sim["precio_actual_con_iva"] == 3490 and sim["unidades_mes_hoy"] > 0
    assert api.cuerpos[0]["system"][1]["cache_control"] == {"type": "ephemeral"}
    d = con.execute("SELECT * FROM decision WHERE id=?", (r["propuestas"][0],)).fetchone()
    assert d["estado"] == "propuesta" and d["impacto"] == 60000
    # 2 vueltas de Sonnet: (1000*2 + 200*10 + 3000*0.1) / 1e6 * 2
    assert abs(AS.gasto_mes(con, date.today()) - 2 * (2000 + 2000 + 300) / 1e6) < 1e-9
    assert [m["role"] for m in AS.historial(con, 111)] == ["user", "assistant"]
    assert "Propuesta #" in AS.texto_propuesta(con, d["id"])
    assert AS.resolver(con, d["id"], "a", "guillermo").startswith("✅")
    assert con.execute("SELECT estado FROM decision WHERE id=?", (d["id"],)).fetchone()[0] == "decidida"


def test_tope_del_mes_baja_a_modelo_barato(monkeypatch):
    monkeypatch.setenv("ANTHROPIC_API_KEY", "x")
    con = base()
    con.execute("INSERT INTO asesor_uso(fecha,usd) VALUES (?,60)", (datetime.now().isoformat(),))
    api = FakeAPI([[{"type": "text", "text": "ok"}]])
    r = AS.preguntar(con, "hola", http=api)
    assert api.cuerpos[0]["model"] == AS.MODELOS["barato"] and "modelo más simple" in r["aviso"]


def test_toca_informe():
    con = base()
    assert not AS.toca_informe(con, datetime(2026, 12, 6, 10))           # domingo
    assert not AS.toca_informe(con, datetime(2026, 12, 7, 10))           # lunes sin ventas del sábado
    assert AS.toca_informe(con, datetime(2026, 12, 7, 13, 5))            # a las 13 sale igual
    con.execute("INSERT INTO venta_hora VALUES ('2026-12-05',12,1000,1)")
    assert AS.toca_informe(con, datetime(2026, 12, 7, 10))
    con.execute("INSERT OR REPLACE INTO parametro VALUES ('asesor_ultimo_informe', ?)", (AS.semana_clave(date(2026, 12, 7)),))
    assert not AS.toca_informe(con, datetime(2026, 12, 7, 14))


class FakeTG:
    def __init__(self):
        self.enviados, self.editados = [], []

    def __call__(self, metodo, **d):
        return {}

    def enviar(self, chat, texto, botones=None):
        self.enviados.append((chat, texto, botones))
        return {"message_id": len(self.enviados)}

    def editar(self, chat, mid, texto, botones=None):
        self.editados.append((chat, mid, texto))


def test_bot_asesor_permisos_grupo_y_botones(monkeypatch):
    con = base()
    tg = FakeTG()
    b = BA.Asesor(con, tg, "lazzy_asesor_bot")
    llamadas = []
    monkeypatch.setattr(BA.AS, "preguntar", lambda con, t, **k: llamadas.append((t, k["modo"])) or
                        {"texto": "respuesta", "propuestas": [], "usd": 0.01, "modelo": "m", "aviso": None})
    msg = lambda chat, de, texto, tipo="private": {"message": {"chat": {"id": chat, "type": tipo}, "from": {"id": de}, "text": texto}}
    b.procesar(msg(999, 999, "hola"))
    assert "privado" in tg.enviados[-1][1]
    b.procesar(msg(111, 111, "/fondo ¿abrimos los sábados?"))
    assert llamadas[-1] == ("¿abrimos los sábados?", "fondo") and tg.editados[-1][2] == "respuesta"
    b.procesar(msg(-5, 222, "charla normal del grupo", "group"))
    assert len(llamadas) == 1                                            # en grupo, sin nombrarlo, no responde
    b.procesar(msg(-5, 222, "@lazzy_asesor_bot ¿cómo vamos?", "group"))
    assert llamadas[-1] == ("¿cómo vamos?", "normal")
    b.procesar(msg(-5, 111, "/grupo", "group"))
    assert b.grupo() == -5 and b.destinos() == [111]                     # modo de prueba: solo Guille
    con.execute("INSERT OR REPLACE INTO parametro VALUES ('asesor_sombra','0')")
    assert b.destinos() == [-5]
    i = AS.proponer(con, {"que": "x", "por_que": "y", "quien": "Javi", "impacto_mensual": 1, "como_medir": "z", "revisar": "2027-01-01"})
    q = lambda de: {"callback_query": {"id": "q", "from": {"id": de}, "data": f"ap:{i}:a", "message": {"chat": {"id": 111}, "message_id": 9, "text": "P"}}}
    b.procesar(q(222))
    assert "aprueba Guille" in tg.enviados[-1][1]
    b.procesar(q(111))
    assert con.execute("SELECT estado FROM decision WHERE id=?", (i,)).fetchone()[0] == "decidida"


def test_pagina_asesor(tmp_path, monkeypatch):
    from test_web import client, login
    c, con = client(tmp_path)
    csrf = login(c)
    r = c.get("/asesor")
    assert r.status_code == 200 and "Pregúntale" in r.text and "Modo de prueba" in r.text
    def falso(con, q, chat_id=0, **k):
        AS.guardar_msg(con, chat_id, "user", q)
        AS.guardar_msg(con, chat_id, "assistant", "El latte deja 58%. " + "x" * 5000)      # largo: no cabe en la cookie
        return {"texto": "El latte deja 58%.", "usd": 0.02, "modelo": "claude-sonnet-5-5", "aviso": None, "propuestas": []}
    monkeypatch.setattr(AS, "preguntar", falso)
    c.post("/asesor", data={"csrf": csrf, "accion": "preguntar", "pregunta": "¿margen del latte?"})
    t = c.get("/asesor").text
    assert "El latte deja 58%." in t and "Tú: ¿margen del latte?" in t
    c.post("/asesor", data={"csrf": csrf, "accion": "nueva"})
    assert "El latte deja 58%." not in c.get("/asesor").text
    c.post("/asesor", data={"csrf": csrf, "accion": "ajustes", "tope": "30"})
    assert AS.tope(con) == 30 and "Activo" in c.get("/asesor").text
