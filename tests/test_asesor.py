"""El asesor v2: Opus con memoria, reglas duras, costo, conversación continua, circuito de decisiones y bot."""
import json
from datetime import date, datetime

from lazzy import asesor as AS
from lazzy import bot_asesor as BA
from lazzy import memoria as M
from lazzy.db import connect


def base(tmp_path=None):
    con = connect(str(tmp_path / "a.db") if tmp_path else ":memory:")
    for f in ("2026-11-09", "2026-11-16", "2026-11-23", "2026-11-30"):
        con.execute("INSERT INTO venta_hora VALUES (?,12,119000,10)", (f,))
        con.execute("INSERT INTO venta_producto VALUES (?,'Café','Latte',30,104700)", (f,))
    con.execute("INSERT INTO producto_costo VALUES ('Latte',900,'receta',NULL)")
    con.execute("INSERT INTO telegram_chat VALUES (111,'Guille','guillermo','2026-11-01')")
    con.execute("INSERT INTO telegram_chat VALUES (222,'Javi','javi','2026-11-01')")
    con.commit()
    return con


class R:
    def __init__(self, j, status=200, text=""):
        self._j, self.status_code, self.text = j, status, text or json.dumps(j)

    def json(self):
        return self._j


class FakeAPI:
    def __init__(self, vueltas):
        self.vueltas, self.cuerpos = list(vueltas), []

    def post(self, url, **kw):
        self.cuerpos.append(json.loads(json.dumps(kw["json"])))
        v = self.vueltas.pop(0)
        if isinstance(v, R):
            return v
        return R({"content": v, "stop_reason": "tool_use" if any(b["type"] == "tool_use" for b in v) else "end_turn",
                  "usage": {"input_tokens": 1000, "output_tokens": 200, "cache_read_input_tokens": 3000}})


txt = lambda t: [{"type": "text", "text": t}]
uso = lambda i, n, a: [{"type": "tool_use", "id": i, "name": n, "input": a}]


def test_sql_solo_lectura_y_tablas_prohibidas(tmp_path):
    con = base(tmp_path)
    assert AS.consultar(con, "SELECT SUM(bruto) FROM venta_hora")["filas"] == [[476000]]
    for malo in ("DELETE FROM venta_hora", "SELECT 1; DROP TABLE venta_hora", "SELECT * FROM usuario",
                 "WITH x AS (SELECT 1) INSERT INTO meta VALUES ('a','b',1)"):
        assert "error" in AS.consultar(con, malo)
    assert con.execute("SELECT COUNT(*) FROM venta_hora").fetchone()[0] == 4


def test_opus_con_memoria_cache_y_regla_de_precio(monkeypatch):
    monkeypatch.setenv("ANTHROPIC_API_KEY", "x")
    con = base()
    prop = {"que": "Subir el latte a $3.790", "por_que": "margen", "quien": "Guille", "impacto_mensual": 60000,
            "como_medir": "unidades", "revisar": "2027-01-10"}
    api = FakeAPI([uso("t1", "proponer", prop), uso("t2", "simular_precio", {"producto": "latte", "precio_nuevo": 3790}),
                   uso("t3", "proponer", prop), txt("No conviene **regalar**: sube el latte.")])
    r = AS.preguntar(con, "¿subo el latte?", chat_id=111, usuario="guillermo", http=api, hoy=date(2026, 12, 6))
    c0 = api.cuerpos[0]
    assert c0["model"] == "claude-opus-5-5" and c0["thinking"] == {"type": "adaptive"} and c0["output_config"] == {"effort": "medium"}
    assert c0["system"][1]["cache_control"] == {"type": "ephemeral", "ttl": "1h"} and "estrategia.md" in c0["system"][1]["text"]
    assert "REGLA N.° 1: HONESTIDAD" in c0["system"][0]["text"] and "Hablas con Guille" in c0["system"][2]["text"]
    assert any(t["name"] == "web_search" for t in c0["tools"])
    assert "simular_precio antes" in api.cuerpos[1]["messages"][-1]["content"][0]["content"]       # regla dura
    assert len(r["propuestas"]) == 1 and r["texto"] == "No conviene regalar: sube el latte."
    assert AS.gasto_mes(con) > 0
    # la conversación sigue: la segunda pregunta lleva la primera
    api2 = FakeAPI([txt("Sí, eso dije.")])
    AS.preguntar(con, "¿y entonces?", chat_id=111, usuario="guillermo", http=api2)
    roles = [m["role"] for m in api2.cuerpos[0]["messages"]]
    assert roles == ["user", "assistant", "user"] and "[Guille] ¿subo el latte?" in api2.cuerpos[0]["messages"][0]["content"]


def test_compacta_la_conversacion_larga(monkeypatch):
    monkeypatch.setenv("ANTHROPIC_API_KEY", "x")
    con = base()
    for i in range(20):
        AS.guardar_msg(con, 111, "user", f"pregunta {i} " + "x" * 2000)
        AS.guardar_msg(con, 111, "assistant", f"respuesta {i} " + "y" * 2000)
    api = FakeAPI([txt("- Guille decidió no bajar precios."), txt("ok")])
    AS.preguntar(con, "sigamos", chat_id=111, usuario="guillermo", http=api)
    assert api.cuerpos[0]["model"] == AS.MODELOS["sonnet"]                       # el resumen se hace con Sonnet
    c = api.cuerpos[1]
    assert "no bajar precios" in c["system"][2]["text"]
    assert sum(len(m["content"]) if isinstance(m["content"], str) else 0 for m in c["messages"]) <= AS.QUEDA + 5000
    assert AS.buscar_conversaciones(con, "pregunta 3")["mensajes"]                  # lo antiguo se puede buscar


def test_tope_y_respaldo_de_la_api(monkeypatch):
    monkeypatch.setenv("ANTHROPIC_API_KEY", "x")
    con = base()
    con.execute("INSERT INTO asesor_uso(fecha,usd) VALUES (?,42)", (datetime.now().isoformat(),))
    api = FakeAPI([txt("ok")])
    AS.preguntar(con, "hola", http=api)
    assert api.cuerpos[0]["model"] == AS.MODELOS["sonnet"]                         # sobre el 80%: Sonnet
    con.execute("INSERT INTO asesor_uso(fecha,usd) VALUES (?,10)", (datetime.now().isoformat(),))
    api = FakeAPI([txt("ok")])
    r = AS.preguntar(con, "hola", http=api)
    assert api.cuerpos[0]["model"] == AS.MODELOS["haiku"] and "thinking" not in api.cuerpos[0] and "modelo simple" in r["aviso"]
    con.execute("DELETE FROM asesor_uso")
    api = FakeAPI([R({}, 400, "thinking is not supported"), txt("ok")])
    AS.preguntar(con, "hola", http=api)
    assert "thinking" in api.cuerpos[0] and "thinking" not in api.cuerpos[1]       # quita lo opcional y reintenta


def test_informe_solo_con_semana_completa():
    con = base()
    assert AS.toca_informe(con, datetime(2026, 12, 6, 10)) is None                 # domingo
    assert AS.toca_informe(con, datetime(2026, 12, 7, 10)) is None                 # faltan días: espera
    assert AS.toca_informe(con, datetime(2026, 12, 7, 13, 5)) == "pedir"            # a las 13 pide subir FUDO
    for d in range(1, 6):
        con.execute("INSERT INTO venta_hora VALUES (?,12,1000,1)", (f"2026-12-0{d}",))
    con.execute("INSERT INTO venta_hora VALUES ('2026-11-30',13,1000,1)")
    assert AS.toca_informe(con, datetime(2026, 12, 7, 10)) == "informe"
    s = AS.comparar_semana(con, "2026-12-01")
    assert s["completa"] and s["dias"][0]["base_venta"] == 119000


def test_margen_con_costo_vigente_en_cada_mes():
    con = base()
    con.execute("INSERT INTO producto_costo_hist VALUES ('Latte','2026-01-01',500,'receta')")
    con.execute("INSERT INTO producto_costo_hist VALUES ('Latte','2026-11-20',900,'receta')")
    con.execute("INSERT INTO venta_producto VALUES ('2026-10-05','Café','Latte',10,34900)")
    p = AS.productos(con, "2026-10-01", "2026-10-31")["productos"][0]
    assert p["costo_unit_sin_iva"] == 500


def test_memoria_motivos_evaluacion_y_tareas():
    from lazzy.bot import tarea_hecha
    con = base()
    assert "estrategia.md" in M.todo(con) and M.herramienta(con, {"comando": "agregar", "archivo": "personas.md", "texto": "- Guille: odia los rodeos."})["ok"]
    assert "odia los rodeos" in M.leer(con, "personas.md")
    assert "error" in M.herramienta(con, {"comando": "crear", "archivo": "../x", "texto": "a"})
    i = AS.proponer(con, {"que": "Sacar la Torta Chocolate Manjar", "por_que": "18% de margen", "quien": "Guille y Javi",
                          "impacto_mensual": 8000, "como_medir": "venta de pastelería", "revisar": "2026-12-01"})["id"]
    AS.resolver(con, i, "a", "guillermo")
    ts = AS.tareas_de(con, i)
    assert len(ts) == 2
    tarea_hecha(con, ts[0])
    assert con.execute("SELECT estado FROM decision WHERE id=?", (i,)).fetchone()[0] == "decidida"
    tarea_hecha(con, ts[1])
    assert con.execute("SELECT estado FROM decision WHERE id=?", (i,)).fetchone()[0] == "hecha"
    assert AS.por_evaluar(con, date(2026, 12, 6))[0]["id"] == i
    AS.evaluar_decision(con, {"id": i, "veredicto": "seguir", "resultado": "La pastelería vendió igual"})
    assert "Funcionó" in M.leer(con, "funciono-y-no.md") and not AS.por_evaluar(con, date(2026, 12, 6))
    j = AS.proponer(con, {"que": "2x1 en filtrados", "por_que": "x", "quien": "Javi", "impacto_mensual": 1, "como_medir": "y", "revisar": "2027-01-01"})["id"]
    AS.resolver(con, j, "d", "guillermo")
    assert "ya lo probamos" in AS.motivo(con, j, "p", "guillermo") and "2x1 en filtrados" in M.leer(con, "rechazos.md")


class FakeTG:
    def __init__(self):
        self.enviados, self.editados = [], []

    def __call__(self, metodo, **d):
        return {}

    def enviar(self, chat, texto, botones=None):
        self.enviados.append((chat, texto, botones))
        return {"message_id": len(self.enviados)}

    def editar(self, chat, mid, texto, botones=None):
        self.editados.append((chat, mid, texto, botones))

    def bajar(self, fid):
        return b"\xff\xd8foto"


def test_bot_asesor(monkeypatch):
    con = base()
    tg = FakeTG()
    b = BA.Asesor(con, tg, "lazzy_asesor_bot")
    llamadas = []
    monkeypatch.setattr(BA.AS, "preguntar", lambda con, t, **k: llamadas.append((t, k["modo"], k.get("adjuntos"))) or
                        {"texto": "respuesta", "propuestas": [], "usd": 0.01, "modelo": "m", "aviso": None})
    msg = lambda chat, de, texto, tipo="private", **x: {"message": {"chat": {"id": chat, "type": tipo}, "from": {"id": de}, "text": texto, **x}}
    b.procesar(msg(999, 999, "hola"))
    assert "privado" in tg.enviados[-1][1]
    b.procesar(msg(111, 111, "/fondo ¿abrimos los sábados?"))
    assert llamadas[-1][:2] == ("¿abrimos los sábados?", "fondo") and tg.editados[-1][2] == "respuesta"
    b.procesar({"message": {"chat": {"id": 111, "type": "private"}, "from": {"id": 111}, "caption": "compara", "photo": [{"file_id": "f", "file_size": 3}]}})
    assert llamadas[-1][0] == "compara" and llamadas[-1][2][0]["type"] == "image"
    b.procesar(msg(-5, 222, "charla del grupo", "group"))
    assert len(llamadas) == 2
    b.procesar(msg(-5, 222, "@lazzy_asesor_bot ¿cómo vamos?", "group"))
    assert llamadas[-1][0] == "¿cómo vamos?"
    b.procesar(msg(-5, 111, "/grupo", "group"))
    assert b.grupo() == -5 and b.destinos() == [111]
    i = AS.proponer(con, {"que": "x", "por_que": "y", "quien": "Javi", "impacto_mensual": 1, "como_medir": "z", "revisar": "2027-01-01"})["id"]
    q = lambda de, data: {"callback_query": {"id": "q", "from": {"id": de}, "data": data, "message": {"chat": {"id": 111}, "message_id": 9, "text": "P"}}}
    b.procesar(q(222, f"ap:{i}:a"))
    assert "aprueba Guille" in tg.enviados[-1][1]
    b.procesar(q(111, f"ap:{i}:a"))
    assert "le llega por el bot de operación a Javi" in tg.editados[-1][2]
    assert con.execute("SELECT para FROM tarea WHERE decision_id=?", (i,)).fetchone()[0] == "javi"
    j = AS.proponer(con, {"que": "otra", "por_que": "y", "quien": "Guille", "impacto_mensual": 1, "como_medir": "z", "revisar": "2027-01-01"})["id"]
    b.procesar(q(111, f"ap:{j}:d"))
    assert tg.editados[-1][3][0][0]["callback_data"].startswith(f"mo:{j}:")
    b.procesar(q(111, f"mo:{j}:n"))
    assert "otra" in M.leer(con, "rechazos.md")


def test_pagina_y_chat_del_asesor(tmp_path, monkeypatch):
    import time
    from test_web import client, login
    c, con = client(tmp_path)
    csrf = login(c)
    r = c.get("/asesor")
    assert r.status_code == 200 and 'id="asesor-en-pagina"' in r.text and "estrategia.md" in r.text
    assert 'name="csrf"' in c.get("/").text and "asesor.js" in c.get("/").text          # el chat está en todas las páginas
    d = c.get("/api/asesor?seccion=Productos").json()
    assert d["mensajes"] == [] and "precio" in d["sugerencias"][0] and d["puede_aprobar"]

    def falso(con, q, chat_id=0, avisar=None, formato="telegram", **k):
        assert formato == "panel" and "Estoy mirando la página «Productos › Márgenes»" in q
        avisar("Revisando márgenes por producto")
        AS.guardar_msg(con, chat_id, "user", q)
        i = AS.proponer(con, {"que": "Subir latte", "por_que": "x", "quien": "Guille", "impacto_mensual": 9, "como_medir": "y", "revisar": "2027-01-01"})["id"]
        AS.guardar_msg(con, chat_id, "assistant", "El latte deja **58%**.")
        return {"texto": "El latte deja **58%**.", "usd": 0.02, "modelo": "claude-opus-5-5", "aviso": None, "propuestas": [i]}
    monkeypatch.setattr(AS, "preguntar", falso)
    assert c.post("/api/asesor/preguntar", json={"texto": "¿margen?"}).status_code == 403            # sin csrf
    t = c.post("/api/asesor/preguntar", headers={"X-CSRF": csrf},
               json={"texto": "¿margen del latte?", "pagina": {"titulo": "Productos › Márgenes", "texto": "Latte 58%"}}).json()["trabajo"]
    for _ in range(50):
        j = c.get(f"/api/asesor/trabajo/{t}").json()
        if j["estado"] != "pensando":
            break
        time.sleep(0.05)
    assert j["estado"] == "listo" and j["pasos"] == ["Revisando márgenes por producto"] and j["respuesta"]["propuestas"][0]["que"] == "Subir latte"
    d = c.get("/api/asesor").json()
    assert d["mensajes"][-1]["texto"] == "El latte deja **58%**." and d["propuestas"][0]["que"] == "Subir latte"
    pid = d["propuestas"][0]["id"]
    r = c.post("/api/asesor/propuesta", headers={"X-CSRF": csrf}, json={"id": pid, "accion": "descartar", "motivo": "n"}).json()
    assert "No la vuelvo a proponer" in r["nota"] and r["propuesta"]["estado"] == "descartada"
    c.post("/api/asesor/nueva", headers={"X-CSRF": csrf}, json={})
    assert all(m["antiguo"] for m in c.get("/api/asesor").json()["mensajes"])
    c.post("/asesor", data={"csrf": csrf, "accion": "memoria", "ruta": "competencia.md", "contenido": "Robusta: latte $3.800"})
    assert M.leer(con, "competencia.md") == "Robusta: latte $3.800"
    c.post("/asesor", data={"csrf": csrf, "accion": "ajustes", "tope": "30"})
    assert AS.tope(con) == 30 and "Activo" in c.get("/asesor").text


def test_memoria_no_finge_guardar():
    con = base()
    antes = M.leer(con, "rechazos.md")
    assert "error" in M.herramienta(con, {"comando": "agregar", "archivo": "rechazos.md"})
    assert M.herramienta(con, {"comando": "agregar", "archivo": "rechazos.md", "contenido": "- 2x1 los martes: descartado."})["ok"]
    assert M.leer(con, "rechazos.md") != antes and "2x1" in M.leer(con, "rechazos.md")


def test_control_si_dice_que_guardo_sin_guardar(monkeypatch):
    monkeypatch.setenv("ANTHROPIC_API_KEY", "x")
    con = base()
    r = AS.preguntar(con, "descarta eso", http=FakeAPI([txt("Listo, lo anoté en la memoria.")]))
    assert "Control automático" in r["texto"]
    r = AS.preguntar(con, "descarta eso", http=FakeAPI([uso("m", "memoria", {"comando": "agregar", "archivo": "rechazos.md", "texto": "- x"}),
                                                       txt("Listo, lo anoté.")]))
    assert "Control automático" not in r["texto"]


def test_senales_de_negocio_pasan_por_el_asesor(monkeypatch):
    from lazzy import alertas as AL
    monkeypatch.setenv("ANTHROPIC_API_KEY", "x")
    con = base()
    monkeypatch.setattr(AL, "alzas", lambda con, hoy: ["⚠️ La leche subió 12%"])
    monkeypatch.setattr(AL, "stock_bajo", lambda con, hoy: ["📦 Bajo el mínimo: brownies"])
    for f in ("dias_bajos", "facturas_faltantes", "metas", "servicios", "vitrina"):
        monkeypatch.setattr(AL, f, lambda con, hoy: [])
    AL.revisar(con, date(2026, 12, 7), asesor=True)
    assert [r[0] for r in con.execute("SELECT texto FROM notificacion")] == ["📦 Bajo el mínimo: brownies"]
    assert AS.senales_pendientes(con)[0]["texto"] == "⚠️ La leche subió 12%"
    assert AS.analizar_senales(con, http=FakeAPI([txt("NADA")])) is None and not AS.senales_pendientes(con)
    con.execute("INSERT INTO asesor_senal(fecha,texto) VALUES ('x','Día bajo: martes −30%')")
    r = AS.analizar_senales(con, http=FakeAPI([txt("El martes cayó por la lluvia; no hacer nada.")]))
    assert "lluvia" in r["texto"]


def test_bot_operacion_hoy_tareas_y_derivar(tmp_path, monkeypatch):
    from lazzy import bot as B
    con = base()
    i = AS.proponer(con, {"que": "Poner el brownie adelante", "por_que": "x", "quien": "Javi", "impacto_mensual": 1, "como_medir": "y", "revisar": "2027-01-01"})["id"]
    AS.resolver(con, i, "a", "guillermo")
    AS.tareas_de(con, i)
    t = B.texto_hoy(con, "javi", date(2026, 12, 7))
    assert "Poner el brownie adelante" in t
    tg = FakeTG()
    B.enviar_tareas(con, tg)
    assert tg.enviados[-1][0] == 222 and tg.enviados[-1][2][0][0]["callback_data"].startswith("th:")
    con.execute("UPDATE tarea SET enviado='2026-01-01T00:00:00'")
    B.enviar_tareas(con, tg)
    assert "Recordatorio" in tg.enviados[-1][1]
    n = len(tg.enviados)
    B.enviar_tareas(con, tg)
    assert len(tg.enviados) == n                                        # se recuerda una sola vez
    assert B.ANALISIS.search("¿conviene subir el latte?") and not B.ANALISIS.search("¿cuánto vendimos ayer?")


def test_si_no_hay_texto_responde_con_lo_consultado(tmp_path, monkeypatch):
    monkeypatch.setenv("ANTHROPIC_API_KEY", "x")
    con = base(tmp_path)
    vacio = R({"content": [{"type": "thinking", "thinking": "...", "signature": "x"}], "stop_reason": "max_tokens",
               "usage": {"input_tokens": 10, "output_tokens": 10}})
    api = FakeAPI([uso("t1", "consultar_datos", {"sql": "SELECT 1"}), vacio, txt("Respuesta final con lo consultado.")])
    r = AS.preguntar(con, "¿cómo vamos?", http=api, guardar=False)
    assert r["texto"] == "Respuesta final con lo consultado."
    assert api.cuerpos[-1]["tool_choice"] == {"type": "none"} and "thinking" not in api.cuerpos[-1]
