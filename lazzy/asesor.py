"""El asesor: un agente que conversa con los datos del panel, propone con números y escribe el informe de los lunes.

Corre con su propio bot de Telegram (dentro del proceso del bot de operación) y con modelos de Anthropic con herramientas.
Costo bajo control: el contexto fijo va en caché, la conversación guarda solo los últimos mensajes, cada pregunta tiene
un tope de vueltas y el mes tiene un tope en dólares (al pasarlo baja a un modelo barato en vez de apagarse)."""
import json
import os
import re
import sqlite3
from datetime import date, datetime, timedelta

import httpx

from . import contexto as K
from . import finance as F
from . import metas as MT
from . import preguntas as P

API = "https://api.anthropic.com/v1/messages"
MODELOS = {"normal": "claude-sonnet-5-5", "fondo": "claude-opus-5-5", "barato": "claude-haiku-5-5"}
# US$ por millón de tokens: entrada, salida, lectura de caché, escritura de caché
PRECIOS = {"claude-sonnet-5-5": (2.0, 10.0, 0.10, 2.5), "claude-opus-5-5": (4.0, 20.0, 0.20, 5.0),
           "claude-haiku-5-5": (0.10, 0.50, 0.01, 0.125)}
TOPE_USD = 50.0
VUELTAS = 6
HISTORIAL = 6           # mensajes de la conversación que se recuerdan (3 preguntas y respuestas)
PROHIBIDAS = {"usuario", "telegram_codigo", "telegram_chat", "captura"}

INSTRUCCIONES = """Eres el asesor de Lazzy Coffee: estratega, gerente y analista a la vez. Tu único objetivo es que el café sea un
éxito rentable y deje buenos ingresos: $6.000.000 al mes con IVA a fines de 2027 y 25% de ganancia sobre la venta sin IVA.
Hablas con Guille (dueño, decide lo grande) y Javi (encargada del local, ejecuta en el local), por Telegram.

Cómo trabajas:
- Todo número sale de tus herramientas o de los datos de abajo. Nunca inventes cifras. Di de dónde sale (ej. "ventas de FUDO de noviembre").
- Di siempre si un monto es con IVA o sin IVA. Las ventas de FUDO (columna bruto) son con IVA; costos y facturas, sin IVA. IVA 19%.
- Sé crítico y honesto: si una idea es mala, dilo y por qué. No rellenes ni felicites.
- Respuestas cortas para Telegram: 3 a 10 líneas, sin títulos ni asteriscos ni tablas. Listas con guiones si ayudan.
- Si recomiendas algo, que sea concreto: qué, quién, cuánto, cuánto se espera ganar al mes y cómo se mide. Indica tu confianza (alta, media o baja) en una frase.
- No saques conclusiones de menos de 2 semanas comparables; compara mismos días de la semana y sin feriados ni eventos.
- Nunca propongas un precio bajo el costo ni una oferta que deje menos de 50% de margen sin decirlo explícitamente.
- Usa la herramienta proponer solo para cambios que valgan la pena (al menos $50.000 al mes o un aprendizaje clave). Guille los aprueba con un botón.
- Usa recordar para guardar aprendizajes duraderos del negocio (no datos que ya están en el panel).
- Si te falta un dato, dilo y di cómo conseguirlo (ej. "sube las ventas de FUDO de esta semana").
- Escribe en español de Chile, cercano y claro. Montos con punto de miles ($1.250.000)."""

ESQUEMA = """Base de datos (SQLite) que puedes consultar con consultar_datos. Fechas 'AAAA-MM-DD', periodos 'AAAA-MM'.
- venta_hora(fecha, hora, bruto, tickets): venta CON IVA y cantidad de ventas por hora (FUDO). Domingo cerrado.
- venta_producto(fecha, categoria, producto, cantidad, bruto): unidades y venta CON IVA por producto y día. Combos llevan "+" en el nombre.
- venta_medio_pago(fecha, medio, bruto, tickets); venta_origen(fecha, origen, bruto, tickets).
- producto_costo(producto, costo, fuente): costo unitario SIN IVA vigente. producto_costo_hist(producto, desde, costo, fuente).
- receta(producto, insumo_id, cantidad); insumo(id, nombre, unidad, cantidad_formato, precio_formato SIN IVA).
- compra(periodo, tipo_doc, rut, razon_social, folio, fecha_doc, neto, iva_rec, total, categoria): facturas de compra (SII), SIN IVA en neto. tipo_doc 61 = nota de crédito.
- factura_linea(rut, folio, descripcion, cantidad, precio_neto, total_neto): detalle de facturas. proveedor(rut, nombre, categoria).
- costo_fijo(nombre, categoria, monto, desde, hasta): gastos fijos mensuales (sueldos, contadora...). gasto_manual(fecha, descripcion, categoria, neto).
- turno(persona, dia 0=lunes, desde, hasta). meta(periodo, clave, valor): metas (venta = venta SIN IVA del mes; costo_venta_pct; resultado = ganancia).
- stock_conteo(fecha, producto, cantidad); stock_entrada(fecha, producto, cantidad, origen).
- evento(fecha, tipo, producto, titulo, datos): historial de cambios (precios, productos nuevos).
- calendario(fecha, hasta, nombre, tipo, nota, medir): feriados, fechas comerciales y eventos propios. clima(fecha, tmax, tmin, lluvia mm).
- decision(fecha, que, por_que, quien, esperado, revisar, resultado, estado): bitácora. aprendizaje(fecha, texto)."""

HERRAMIENTAS = [
    {"name": "consultar_datos", "description": "Ejecuta una consulta SQL de solo lectura (SELECT) en la base del panel. Devuelve hasta 80 filas. "
     "Usa agregaciones (SUM, GROUP BY) en vez de traer filas sueltas.",
     "input_schema": {"type": "object", "properties": {"sql": {"type": "string"}}, "required": ["sql"]}},
    {"name": "resultado_mes", "description": "Estado de resultados de un mes: venta sin IVA, costo de lo vendido, sueldos, gastos, ganancia y "
     "sus porcentajes, con las líneas principales y la meta del mes.",
     "input_schema": {"type": "object", "properties": {"periodo": {"type": "string", "description": "AAAA-MM"}}, "required": ["periodo"]}},
    {"name": "productos", "description": "Por producto entre dos fechas: unidades, venta con IVA, precio promedio con IVA, costo unitario sin IVA y "
     "margen (sin IVA) por unidad y total. Ordenado por margen total.",
     "input_schema": {"type": "object", "properties": {"desde": {"type": "string"}, "hasta": {"type": "string"},
                                                       "buscar": {"type": "string", "description": "parte del nombre (opcional)"}},
                      "required": ["desde", "hasta"]}},
    {"name": "simular_precio", "description": "Simula un cambio de precio de un producto con la sensibilidad al precio medida en el panel: "
     "unidades al mes, margen al mes antes y después (sin IVA).",
     "input_schema": {"type": "object", "properties": {"producto": {"type": "string"}, "precio_nuevo": {"type": "integer", "description": "con IVA"}},
                      "required": ["producto", "precio_nuevo"]}},
    {"name": "efecto_dia", "description": "Venta de un día contra el promedio de los mismos días de la semana anteriores sin eventos ni feriados. "
     "Opcionalmente cuenta unidades de un producto (parte del nombre).",
     "input_schema": {"type": "object", "properties": {"fecha": {"type": "string"}, "producto": {"type": "string"}}, "required": ["fecha"]}},
    {"name": "proponer", "description": "Crea una propuesta para que Guille la apruebe con un botón. Solo para cambios que valgan la pena.",
     "input_schema": {"type": "object", "properties": {
         "que": {"type": "string", "description": "la acción concreta, en una frase"},
         "por_que": {"type": "string", "description": "el dato que la justifica"},
         "quien": {"type": "string", "enum": ["Guille", "Javi", "Guille y Javi"]},
         "impacto_mensual": {"type": "integer", "description": "pesos de ganancia extra al mes estimados (sin IVA)"},
         "como_medir": {"type": "string"},
         "revisar": {"type": "string", "description": "fecha AAAA-MM-DD para evaluar"}},
         "required": ["que", "por_que", "quien", "impacto_mensual", "como_medir", "revisar"]}},
    {"name": "recordar", "description": "Guarda un aprendizaje duradero del negocio para próximas conversaciones (una frase).",
     "input_schema": {"type": "object", "properties": {"texto": {"type": "string"}}, "required": ["texto"]}},
]


class ErrorAsesor(Exception):
    pass


# ---------------------------------------------------------------- herramientas

def _solo_lectura(con):
    """Conexión aparte, de solo lectura, que además niega las tablas con datos de acceso."""
    ruta = con.execute("PRAGMA database_list").fetchone()[2]
    if ruta:
        lc = sqlite3.connect(f"file:{ruta}?mode=ro", uri=True, check_same_thread=False)
    else:                                   # base en memoria (pruebas): misma conexión, protegida por el autorizador
        lc = con
    lc.row_factory = sqlite3.Row

    def autorizar(accion, a, b, c, d):
        if accion == sqlite3.SQLITE_READ and a in PROHIBIDAS:
            return sqlite3.SQLITE_DENY
        if accion in (sqlite3.SQLITE_SELECT, sqlite3.SQLITE_READ, sqlite3.SQLITE_FUNCTION, sqlite3.SQLITE_RECURSIVE):
            return sqlite3.SQLITE_OK
        return sqlite3.SQLITE_DENY
    lc.set_authorizer(autorizar)
    return lc


def consultar(con, sql, filas=80):
    sql = sql.strip().rstrip(";")
    if not re.match(r"(?is)^\s*(select|with)\b", sql) or ";" in sql:
        return {"error": "Solo se permite una consulta SELECT."}
    lc = _solo_lectura(con)
    pasos = [0]

    def corte():
        pasos[0] += 1
        return 1 if pasos[0] > 400 else 0      # ~4 millones de instrucciones: corta consultas pesadas
    lc.set_progress_handler(corte, 10000)
    try:
        cur = lc.execute(sql)
        cols = [c[0] for c in cur.description or []]
        rows = cur.fetchmany(filas + 1)
        return {"columnas": cols, "filas": [list(r) for r in rows[:filas]], "cortado": len(rows) > filas}
    except sqlite3.Error as e:
        return {"error": str(e)}
    finally:
        lc.set_progress_handler(None, 0)
        lc.set_authorizer(None)
        if lc is not con:
            lc.close()


def resultado_mes(con, periodo):
    cfg = F.load_cfg(con)
    if periodo not in F.periodos(con):
        return {"error": f"No hay ventas de {periodo}."}
    p = F.pnl_mes(con, periodo, cfg)
    lineas = {g: dict(sorted(v.items(), key=lambda x: -x[1])[:6]) for g, v in p["lineas"].items()}
    return {"periodo": periodo, "venta_sin_iva": p["ventas"]["neto"], "venta_con_iva": p["ventas"]["bruto"],
            "dias_abiertos": p["ventas"]["dias_abiertos"], "costo_venta": p["costo_venta"], "sueldos": p["personal"],
            "gastos_local": p["gasto_operacional"], "sin_clasificar": p["sin_clasificar"], "ganancia": p["resultado_operacional"],
            "pct": p["pct"], "lineas": lineas, "tiene_facturas_sii": p["tiene_compras"], "meta": MT.leer(con, periodo)}


def productos(con, desde, hasta, buscar=None):
    cfg = F.load_cfg(con)
    iva = cfg["empresa"]["iva"]
    q = ("SELECT producto, categoria, SUM(cantidad) u, SUM(bruto) b FROM venta_producto WHERE fecha BETWEEN ? AND ? "
         + ("AND lower(producto) LIKE ? " if buscar else "") + "GROUP BY producto HAVING u > 0")
    args = (desde, hasta) + ((f"%{buscar.lower()}%",) if buscar else ())
    out = []
    for r in con.execute(q, args):
        c = (cfg["costo_producto"].get(r["producto"]) or {}).get("costo")
        precio = r["b"] / r["u"]
        mu = round(precio / (1 + iva) - c) if c is not None else None
        out.append({"producto": r["producto"], "categoria": r["categoria"], "unidades": round(r["u"]), "venta_con_iva": round(r["b"]),
                    "precio_prom_con_iva": round(precio), "costo_unit_sin_iva": c, "margen_unit_sin_iva": mu,
                    "margen_pct": round(100 * mu / (precio / (1 + iva))) if mu is not None and precio else None,
                    "margen_total_sin_iva": round(mu * r["u"]) if mu is not None else None})
    out.sort(key=lambda x: -(x["margen_total_sin_iva"] or 0))
    return {"desde": desde, "hasta": hasta, "productos": out[:40], "total_productos": len(out)}


def simular_precio(con, producto, precio_nuevo):
    from . import simulador as SIM
    cfg = F.load_cfg(con)
    iva = cfg["empresa"]["iva"]
    ult = con.execute("SELECT MAX(fecha) FROM venta_producto").fetchone()[0]
    if not ult:
        return {"error": "No hay ventas cargadas."}
    desde = (date.fromisoformat(ult) - timedelta(days=55)).isoformat()
    r = con.execute("SELECT producto, SUM(cantidad) u, SUM(bruto) b FROM venta_producto WHERE fecha > ? AND lower(producto) = ? "
                    "GROUP BY producto", (desde, producto.lower())).fetchone()
    if not r or not r["u"]:
        r = con.execute("SELECT producto, SUM(cantidad) u, SUM(bruto) b FROM venta_producto WHERE fecha > ? AND lower(producto) LIKE ? "
                        "GROUP BY producto ORDER BY u DESC LIMIT 1", (desde, f"%{producto.lower()}%")).fetchone()
    if not r or not r["u"]:
        return {"error": f"No encontré ventas de «{producto}» en las últimas 8 semanas."}
    c = (cfg["costo_producto"].get(r["producto"]) or {}).get("costo")
    if c is None:
        return {"error": f"«{r['producto']}» no tiene costo cargado."}
    u_mes = r["u"] / 8 * 4.33
    p0 = r["b"] / r["u"]
    e = SIM.elasticidad(con, cfg)
    cambio = (precio_nuevo - p0) / p0
    u1 = max(u_mes * (1 + e["valor"] * cambio), 0)
    m0 = u_mes * (p0 / (1 + iva) - c)
    m1 = u1 * (precio_nuevo / (1 + iva) - c)
    return {"producto": r["producto"], "precio_actual_con_iva": round(p0), "precio_nuevo_con_iva": precio_nuevo, "costo_sin_iva": c,
            "unidades_mes_hoy": round(u_mes), "unidades_mes_estimadas": round(u1), "margen_mes_hoy_sin_iva": round(m0),
            "margen_mes_nuevo_sin_iva": round(m1), "diferencia_mes": round(m1 - m0), "sensibilidad": e["valor"], "sobre_la_sensibilidad": e["texto"]}


def proponer(con, d, usuario="asesor"):
    i = con.execute("INSERT INTO decision(fecha,que,por_que,quien,esperado,revisar,estado,origen,creado,impacto,como_medir) "
                    "VALUES (?,?,?,?,?,?,?,?,?,?,?)",
                    (date.today().isoformat(), d["que"], d.get("por_que"), d.get("quien"),
                     f"+${int(d.get('impacto_mensual') or 0):,} al mes".replace(",", ".") if d.get("impacto_mensual") else None,
                     d.get("revisar"), "propuesta", "asesor", datetime.now().isoformat(timespec="seconds"),
                     int(d.get("impacto_mensual") or 0), d.get("como_medir"))).lastrowid
    con.commit()
    return i


def recordar(con, texto, origen="asesor"):
    con.execute("INSERT INTO aprendizaje(fecha,texto,origen) VALUES (?,?,?)", (date.today().isoformat(), texto.strip()[:500], origen))
    con.commit()


def ejecutar(con, nombre, args, nuevas):
    """Ejecuta una herramienta. Las propuestas creadas se agregan a `nuevas` para mandarlas con botones."""
    try:
        if nombre == "consultar_datos":
            return consultar(con, args.get("sql", ""))
        if nombre == "resultado_mes":
            return resultado_mes(con, args.get("periodo", ""))
        if nombre == "productos":
            return productos(con, args["desde"], args["hasta"], args.get("buscar"))
        if nombre == "simular_precio":
            return simular_precio(con, args["producto"], int(args["precio_nuevo"]))
        if nombre == "efecto_dia":
            return K.efecto(con, args["fecha"], args.get("producto")) or {"error": "Ese día no tiene ventas cargadas o no hay base para comparar."}
        if nombre == "proponer":
            i = proponer(con, args)
            nuevas.append(i)
            return {"ok": True, "id": i, "nota": "La propuesta se manda con botones al terminar tu respuesta; no la repitas entera."}
        if nombre == "recordar":
            recordar(con, args.get("texto", ""))
            return {"ok": True}
        return {"error": f"Herramienta desconocida: {nombre}"}
    except Exception as e:          # un error de una herramienta no debe botar la respuesta
        return {"error": f"{type(e).__name__}: {e}"}


# ---------------------------------------------------------------- costo

def costo(modelo, u):
    pi, po, pr, pw = PRECIOS.get(modelo, PRECIOS[MODELOS["normal"]])
    return (u.get("input_tokens", 0) * pi + u.get("output_tokens", 0) * po + u.get("cache_read_input_tokens", 0) * pr
            + u.get("cache_creation_input_tokens", 0) * pw) / 1e6


def gasto_mes(con, hoy=None):
    mes = (hoy or date.today()).strftime("%Y-%m")
    return con.execute("SELECT COALESCE(SUM(usd),0) FROM asesor_uso WHERE fecha LIKE ?", (mes + "%",)).fetchone()[0]


def tope(con):
    r = con.execute("SELECT valor FROM parametro WHERE clave='asesor_tope_usd'").fetchone()
    return float(r[0]) if r else TOPE_USD


def _registrar(con, usuario, tipo, modelo, u, usd):
    con.execute("INSERT INTO asesor_uso(fecha,usuario,tipo,modelo,entrada,salida,cache_lect,cache_escr,usd) VALUES (?,?,?,?,?,?,?,?,?)",
                (datetime.now().isoformat(timespec="seconds"), usuario, tipo, modelo, u.get("input_tokens", 0), u.get("output_tokens", 0),
                 u.get("cache_read_input_tokens", 0), u.get("cache_creation_input_tokens", 0), round(usd, 5)))
    con.commit()


# ---------------------------------------------------------------- memoria

def historial(con, chat_id):
    rows = con.execute("SELECT rol, texto FROM asesor_msg WHERE chat_id=? ORDER BY id DESC LIMIT ?", (chat_id, HISTORIAL)).fetchall()
    msgs = [{"role": r["rol"], "content": r["texto"][:1500]} for r in reversed(rows)]
    while msgs and msgs[0]["role"] != "user":
        msgs.pop(0)
    return msgs


def guardar_msg(con, chat_id, rol, texto):
    con.execute("INSERT INTO asesor_msg(chat_id,rol,texto,creado) VALUES (?,?,?,?)",
                (chat_id, rol, texto, datetime.now().isoformat(timespec="seconds")))
    con.commit()


def olvidar(con, chat_id):
    con.execute("DELETE FROM asesor_msg WHERE chat_id=?", (chat_id,))
    con.commit()


def estado_actual(con, hoy=None):
    """Lo que cambia cada día: va después del bloque en caché."""
    hoy = hoy or date.today()
    out = [P.contexto(con, hoy)]
    ap = con.execute("SELECT fecha, texto FROM aprendizaje ORDER BY id DESC LIMIT 15").fetchall()
    if ap:
        out.append("Aprendizajes guardados: " + " | ".join(f"{r['fecha']}: {r['texto']}" for r in ap))
    pr = con.execute("SELECT id, fecha, que, estado, revisar FROM decision WHERE estado IN ('propuesta','decidida') ORDER BY id DESC LIMIT 10").fetchall()
    if pr:
        out.append("Propuestas y decisiones en curso: " + " | ".join(f"#{r['id']} {r['fecha']} [{r['estado']}] {r['que']}"
                                                                   + (f" (revisar {r['revisar']})" if r["revisar"] else "") for r in pr))
    return "\n".join(out)


# ---------------------------------------------------------------- conversación

def _clave():
    from .claves import leer
    k = os.environ.get("ANTHROPIC_API_KEY") or leer().get("ANTHROPIC_API_KEY")
    if not k:
        raise ErrorAsesor("Falta la clave de Anthropic en el panel (Configuración → Bot de Telegram).")
    return k


def preguntar(con, texto, chat_id=0, usuario="", modo="normal", tipo="pregunta", http=httpx, hoy=None, guardar=True,
              max_tokens=None):
    """Responde una pregunta con herramientas. Devuelve {"texto", "propuestas": [ids], "usd", "modelo", "aviso"}."""
    gastado, limite = gasto_mes(con, hoy), tope(con)
    aviso = None
    if gastado >= limite:
        modo = "barato"
        aviso = f"Este mes ya se gastaron US${gastado:.2f} de US${limite:.0f}: respondo con un modelo más simple hasta fin de mes."
    modelo = MODELOS[modo]
    system = [{"type": "text", "text": INSTRUCCIONES + "\n\n" + ESQUEMA},
              {"type": "text", "text": "DATOS DEL PANEL HOY:\n" + estado_actual(con, hoy), "cache_control": {"type": "ephemeral"}}]
    msgs = (historial(con, chat_id) if chat_id else []) + [{"role": "user", "content": texto[:3000]}]
    usd, nuevas, total = 0.0, [], {}
    clave = _clave()
    for vuelta in range(VUELTAS):
        cuerpo = {"model": modelo, "max_tokens": max_tokens or (3000 if modo == "fondo" else 1500), "system": system,
                  "messages": msgs, "tools": HERRAMIENTAS}
        if vuelta == VUELTAS - 1:
            cuerpo["tool_choice"] = {"type": "none"}          # última vuelta: tiene que responder con lo que tiene
        r = http.post(API, timeout=180, headers={"x-api-key": clave, "anthropic-version": "2023-06-01"}, json=cuerpo)
        if r.status_code >= 400:
            raise ErrorAsesor(f"La API respondió {r.status_code}: {r.text[:200]}")
        j = r.json()
        u = j.get("usage", {})
        c = costo(modelo, u)
        usd += c
        for k, v in u.items():
            if isinstance(v, int):
                total[k] = total.get(k, 0) + v
        contenido = j.get("content", [])
        usos = [b for b in contenido if b.get("type") == "tool_use"]
        if not usos:
            break
        msgs.append({"role": "assistant", "content": contenido})
        msgs.append({"role": "user", "content": [
            {"type": "tool_result", "tool_use_id": b["id"],
             "content": json.dumps(ejecutar(con, b["name"], b.get("input") or {}, nuevas), ensure_ascii=False, default=str)[:12000]}
            for b in usos]})
    _registrar(con, usuario, tipo, modelo, total, usd)
    txt = "".join(b.get("text", "") for b in contenido if b.get("type") == "text").strip().replace("**", "")
    txt = txt or "No logré armar una respuesta con los datos. Prueba preguntando más específico."
    if guardar and chat_id:
        guardar_msg(con, chat_id, "user", texto[:3000])
        guardar_msg(con, chat_id, "assistant", txt)
    if not aviso and gastado < 0.8 * limite <= gastado + usd:
        aviso = f"Aviso: el asesor ya usó US${gastado + usd:.2f} de los US${limite:.0f} del mes."
    return {"texto": txt, "propuestas": nuevas, "usd": usd, "modelo": modelo, "aviso": aviso}


# ---------------------------------------------------------------- informe semanal

INFORME = """Escribe el informe semanal del lunes {hoy} para Guille y Javi. Antes de escribir, revisa con tus herramientas la semana pasada
(lunes a sábado) contra las 4 semanas anteriores, el mes en curso contra su meta, los productos y lo que diga el calendario.
Formato fijo, corto, en texto plano para Telegram (sin asteriscos):
1) Cómo vamos: venta de la semana con IVA y diferencia contra el promedio de 4 semanas; el mes contra la meta (a qué ritmo cierra).
2) Qué pasó y por qué: máximo 3 puntos con datos (días, productos, clima, eventos).
3) Pruebas y decisiones en curso: qué dicen los datos de cada una con fecha de revisión cumplida.
4) Propuestas: solo si alguna vale la pena (crea cada una con la herramienta proponer, máximo 3). Si no hay nada bueno, escribe "Esta semana no propongo cambios" y por qué.
Termina con lo que viene la próxima semana (eventos, feriados, clima) en una línea."""


def semana_clave(hoy):
    y, w, _ = hoy.isocalendar()
    return f"{y}-W{w:02d}"


def toca_informe(con, ahora):
    """Lunes, una vez por semana: apenas estén las ventas hasta el sábado, o desde las 13:00 con lo que haya."""
    if ahora.weekday() != 0 or ahora.hour < 9:
        return False
    hecho = (con.execute("SELECT valor FROM parametro WHERE clave='asesor_ultimo_informe'").fetchone() or [""])[0]
    if hecho == semana_clave(ahora.date()):
        return False
    ult = con.execute("SELECT MAX(fecha) FROM venta_hora").fetchone()[0] or ""
    sabado = (ahora.date() - timedelta(days=2)).isoformat()
    return ult >= sabado or ahora.hour >= 13


def informe(con, hoy=None, http=httpx):
    hoy = hoy or date.today()
    r = preguntar(con, INFORME.format(hoy=hoy.isoformat()), modo="fondo", tipo="informe", http=http, hoy=hoy, guardar=False,
                  max_tokens=2500)
    con.execute("INSERT INTO asesor_informe(fecha,semana,texto,modelo,usd) VALUES (?,?,?,?,?)",
                (datetime.now().isoformat(timespec="seconds"), semana_clave(hoy), r["texto"], r["modelo"], round(r["usd"], 4)))
    con.execute("INSERT OR REPLACE INTO parametro VALUES ('asesor_ultimo_informe', ?)", (semana_clave(hoy),))
    con.commit()
    return r


# ---------------------------------------------------------------- propuestas

def texto_propuesta(con, i):
    d = con.execute("SELECT * FROM decision WHERE id=?", (i,)).fetchone()
    if not d:
        return None
    rev = f"{int(d['revisar'][8:10])}/{int(d['revisar'][5:7])}" if d["revisar"] else "—"
    imp = f"+${d['impacto']:,}".replace(",", ".") + " al mes (estimado, sin IVA)" if d["impacto"] else "sin estimar"
    return (f"💡 Propuesta #{d['id']}\n{d['que']}\n\nPor qué: {d['por_que'] or '—'}\nQuién: {d['quien'] or '—'}\nImpacto: {imp}\n"
            f"Cómo se mide: {d['como_medir'] or '—'}\nSe revisa el {rev}")


def botones_propuesta(i):
    return [[{"text": "✅ Aprobar", "callback_data": f"ap:{i}:a"}, {"text": "Descartar", "callback_data": f"ap:{i}:d"},
             {"text": "Más adelante", "callback_data": f"ap:{i}:l"}]]


def resolver(con, i, accion, usuario):
    estados = {"a": "decidida", "d": "descartada", "l": "propuesta"}
    d = con.execute("SELECT estado FROM decision WHERE id=?", (i,)).fetchone()
    if not d:
        return None
    if accion == "l":
        nota = "⏸ Queda para más adelante."
    else:
        con.execute("UPDATE decision SET estado=?, fecha=?, quien=COALESCE(quien, ?) WHERE id=?",
                    (estados[accion], date.today().isoformat(), usuario, i))
        nota = f"✅ Aprobada por {usuario.capitalize()}." if accion == "a" else f"Descartada por {usuario.capitalize()}."
    con.commit()
    return nota


def resumen_uso(con, hoy=None):
    hoy = hoy or date.today()
    mes = hoy.strftime("%Y-%m")
    r = con.execute("SELECT COUNT(*) n, COALESCE(SUM(usd),0) usd FROM asesor_uso WHERE fecha LIKE ?", (mes + "%",)).fetchone()
    por = con.execute("SELECT tipo, COUNT(*) n, SUM(usd) usd FROM asesor_uso WHERE fecha LIKE ? GROUP BY tipo", (mes + "%",)).fetchall()
    return {"n": r["n"], "usd": r["usd"], "tope": tope(con), "por_tipo": [dict(x) for x in por]}
