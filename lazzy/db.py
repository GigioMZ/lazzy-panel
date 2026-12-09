import sqlite3
from pathlib import Path

SCHEMA = """
CREATE TABLE IF NOT EXISTS venta_hora(
  fecha TEXT NOT NULL, hora INTEGER NOT NULL, bruto INTEGER NOT NULL, tickets INTEGER NOT NULL,
  PRIMARY KEY(fecha, hora));
CREATE TABLE IF NOT EXISTS venta_medio_pago(
  fecha TEXT NOT NULL, medio TEXT NOT NULL, bruto INTEGER NOT NULL, tickets INTEGER NOT NULL,
  PRIMARY KEY(fecha, medio));
CREATE TABLE IF NOT EXISTS venta_origen(
  fecha TEXT NOT NULL, origen TEXT NOT NULL, bruto INTEGER NOT NULL, tickets INTEGER NOT NULL,
  PRIMARY KEY(fecha, origen));
CREATE TABLE IF NOT EXISTS venta_producto(
  fecha TEXT NOT NULL, categoria TEXT NOT NULL, producto TEXT NOT NULL,
  cantidad REAL NOT NULL, bruto INTEGER NOT NULL,
  PRIMARY KEY(fecha, categoria, producto));
CREATE TABLE IF NOT EXISTS compra(
  periodo TEXT NOT NULL,            -- periodo tributario AAAA-MM (define el crédito IVA)
  tipo_doc INTEGER NOT NULL,        -- 33 factura, 34 exenta, 61 nota de crédito, 56 nota de débito
  rut TEXT NOT NULL, razon_social TEXT NOT NULL, folio INTEGER NOT NULL,
  fecha_doc TEXT NOT NULL,
  exento INTEGER NOT NULL, neto INTEGER NOT NULL, iva_rec INTEGER NOT NULL,
  iva_no_rec INTEGER NOT NULL, total INTEGER NOT NULL,
  activo_fijo_neto INTEGER NOT NULL DEFAULT 0,
  categoria TEXT,                   -- override manual; si es NULL se usa el mapa de proveedores
  PRIMARY KEY(tipo_doc, rut, folio));
CREATE TABLE IF NOT EXISTS gasto_manual(   -- gastos sin factura electrónica (boletas, efectivo, cuentas)
  id INTEGER PRIMARY KEY, fecha TEXT NOT NULL, descripcion TEXT NOT NULL,
  categoria TEXT NOT NULL, neto INTEGER NOT NULL, iva_rec INTEGER NOT NULL DEFAULT 0);
CREATE TABLE IF NOT EXISTS proveedor(rut TEXT PRIMARY KEY, nombre TEXT, categoria TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS costo_fijo(
  id INTEGER PRIMARY KEY, nombre TEXT NOT NULL, categoria TEXT NOT NULL, monto INTEGER NOT NULL,
  desde TEXT NOT NULL, hasta TEXT);
CREATE TABLE IF NOT EXISTS producto_costo(      -- costo neto unitario fijado a mano o desde factura
  producto TEXT PRIMARY KEY, costo INTEGER NOT NULL, fuente TEXT NOT NULL, actualizado TEXT);
CREATE TABLE IF NOT EXISTS insumo(              -- precio neto por formato de compra
  id INTEGER PRIMARY KEY, nombre TEXT UNIQUE NOT NULL, unidad TEXT NOT NULL,
  cantidad_formato REAL NOT NULL, precio_formato INTEGER NOT NULL, actualizado TEXT);
CREATE TABLE IF NOT EXISTS receta(              -- si un producto tiene receta, su costo se calcula desde aquí
  producto TEXT NOT NULL, insumo_id INTEGER NOT NULL REFERENCES insumo(id), cantidad REAL NOT NULL,
  PRIMARY KEY(producto, insumo_id));
CREATE TABLE IF NOT EXISTS parametro(clave TEXT PRIMARY KEY, valor TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS usuario(nombre TEXT PRIMARY KEY, hash TEXT NOT NULL, salt TEXT NOT NULL);
"""


def _m1(con):
    """Historial de costos: cada cambio queda con su fecha, así los meses pasados usan el costo de su época."""
    con.executescript("""
    CREATE TABLE IF NOT EXISTS producto_costo_hist(
      producto TEXT NOT NULL, desde TEXT NOT NULL, costo INTEGER, fuente TEXT, PRIMARY KEY(producto, desde));
    CREATE TABLE IF NOT EXISTS insumo_hist(
      insumo_id INTEGER NOT NULL, desde TEXT NOT NULL, cantidad_formato REAL NOT NULL, precio_formato INTEGER NOT NULL,
      PRIMARY KEY(insumo_id, desde));
    CREATE INDEX IF NOT EXISTS ix_compra_fecha ON compra(fecha_doc);
    CREATE INDEX IF NOT EXISTS ix_compra_periodo ON compra(periodo);
    """)
    con.execute("INSERT OR IGNORE INTO producto_costo_hist SELECT producto, '2000-01-01', costo, fuente FROM producto_costo")
    con.execute("INSERT OR IGNORE INTO insumo_hist SELECT id, '2000-01-01', cantidad_formato, precio_formato FROM insumo")


def _m2(con):
    """Bot de Telegram: detalle de facturas, gastos con origen, vinculación de chats y uso de la API."""
    con.executescript("""
    ALTER TABLE compra ADD COLUMN origen TEXT DEFAULT 'sii';
    ALTER TABLE gasto_manual ADD COLUMN origen TEXT DEFAULT 'panel';
    ALTER TABLE gasto_manual ADD COLUMN creado TEXT;
    ALTER TABLE gasto_manual ADD COLUMN usuario TEXT;
    ALTER TABLE costo_fijo ADD COLUMN estimado INTEGER NOT NULL DEFAULT 0;
    CREATE TABLE IF NOT EXISTS factura_linea(
      tipo_doc INTEGER NOT NULL, rut TEXT NOT NULL, folio INTEGER NOT NULL, n INTEGER NOT NULL,
      descripcion TEXT NOT NULL, cantidad REAL, precio_neto REAL, total_neto INTEGER,
      PRIMARY KEY(tipo_doc, rut, folio, n));
    CREATE TABLE IF NOT EXISTS telegram_chat(chat_id INTEGER PRIMARY KEY, nombre TEXT, usuario TEXT, creado TEXT);
    CREATE TABLE IF NOT EXISTS telegram_codigo(codigo TEXT PRIMARY KEY, usuario TEXT NOT NULL, expira TEXT NOT NULL);
    CREATE TABLE IF NOT EXISTS captura(
      id INTEGER PRIMARY KEY, chat_id INTEGER, usuario TEXT, creado TEXT NOT NULL, estado TEXT NOT NULL,
      tipo TEXT, datos TEXT NOT NULL, archivo TEXT, resultado TEXT);
    CREATE TABLE IF NOT EXISTS api_uso(fecha TEXT NOT NULL, tipo TEXT, entrada INTEGER, salida INTEGER);
    """)
    # Estimaciones que se reemplazan cuando llega el gasto real del mes por el bot
    con.execute("UPDATE costo_fijo SET estimado=1 WHERE nombre LIKE 'Cuentas%' OR nombre LIKE 'Sándwiches%'")
    con.execute("INSERT OR IGNORE INTO parametro VALUES ('rut_empresa', '77618245-1')")


def _m3(con):
    """Alias de proveedores, vínculos factura→producto/insumo, seguimiento de decisiones y avisos."""
    con.executescript("""
    CREATE TABLE IF NOT EXISTS proveedor_alias(rut TEXT PRIMARY KEY, alias TEXT NOT NULL);
    ALTER TABLE factura_linea ADD COLUMN texto TEXT;
    CREATE TABLE IF NOT EXISTS vinculo(
      rut TEXT NOT NULL, clave TEXT NOT NULL, tipo TEXT NOT NULL, destino TEXT NOT NULL,
      divisor REAL NOT NULL DEFAULT 1, PRIMARY KEY(rut, clave));
    CREATE TABLE IF NOT EXISTS evento(
      id INTEGER PRIMARY KEY, fecha TEXT NOT NULL, tipo TEXT NOT NULL, producto TEXT, titulo TEXT,
      datos TEXT, origen TEXT NOT NULL DEFAULT 'auto', nota TEXT, estado TEXT NOT NULL DEFAULT 'activo', creado TEXT);
    CREATE INDEX IF NOT EXISTS ix_evento ON evento(tipo, producto, fecha);
    CREATE TABLE IF NOT EXISTS notificacion(id INTEGER PRIMARY KEY, creado TEXT, texto TEXT NOT NULL, enviado TEXT);
    CREATE TABLE IF NOT EXISTS trabajo(
      id INTEGER PRIMARY KEY, creado TEXT, tipo TEXT, estado TEXT, total INTEGER, hechos INTEGER, mensaje TEXT);
    """)
    # Nombres comerciales confirmados (el resto se pone en la ficha de cada proveedor)
    con.executemany("INSERT OR IGNORE INTO proveedor_alias VALUES (?,?)",
                    [("77323879-0", "Cake House"), ("96954210-2", "Surlat")])


# Cada cambio de estructura se agrega al final de esta lista; nunca se edita uno ya publicado.
def _m4(con):
    """Metas mensuales (periodo '*' = vale para todos los meses)."""
    con.executescript("""
    CREATE TABLE IF NOT EXISTS meta(periodo TEXT NOT NULL, clave TEXT NOT NULL, valor REAL NOT NULL, PRIMARY KEY(periodo, clave));
    """)


def _m5(con):
    """Productos creados en el panel, turnos, F29, alertas enviadas; corrige cantidades escritas en la descripción."""
    con.executescript("""
    CREATE TABLE IF NOT EXISTS producto_manual(producto TEXT PRIMARY KEY, categoria TEXT, precio INTEGER, creado TEXT);
    CREATE TABLE IF NOT EXISTS turno(id INTEGER PRIMARY KEY, persona TEXT NOT NULL, dia INTEGER NOT NULL, desde TEXT NOT NULL,
      hasta TEXT NOT NULL, en_resultado INTEGER NOT NULL DEFAULT 1);
    CREATE TABLE IF NOT EXISTS f29(periodo TEXT PRIMARY KEY, debito INTEGER, credito INTEGER, ppm INTEGER, total INTEGER,
      ventas_neto INTEGER, creado TEXT);
    CREATE TABLE IF NOT EXISTS alerta(clave TEXT PRIMARY KEY, fecha TEXT);
    """)
    if not con.execute("SELECT 1 FROM turno").fetchone():
        filas = [("Javi", d, "09:00", "16:30", 1) for d in range(5)] + [("Tupaj", d, "16:30", "21:30", 0) for d in range(5)]
        filas.append(("Tupaj", 5, "10:00", "14:00", 0))
        con.executemany("INSERT INTO turno(persona,dia,desde,hasta,en_resultado) VALUES (?,?,?,?,?)", filas)
    # Comercial Los Lagos vende quesos y fiambres para los sándwiches que ahora hacen ustedes
    con.execute("INSERT OR IGNORE INTO proveedor(rut,nombre,categoria) VALUES ('99583570-3','COMERCIAL LOS LAGOS S A','sandwiches')")
    # desde noviembre 2026 los sándwiches se hacen en el local: termina el estimado del proveedor sin factura
    con.execute("UPDATE costo_fijo SET hasta='2026-10' WHERE estimado=1 AND hasta IS NULL AND nombre LIKE 'S_ndwiches%'")
    from .captura import _clave, cantidad_en_descripcion
    for r in con.execute("SELECT rowid, * FROM factura_linea WHERE cantidad = 1 OR cantidad IS NULL").fetchall():
        ln, cambio = cantidad_en_descripcion({"descripcion": r["texto"] or r["descripcion"], "cantidad": r["cantidad"],
                                              "precio_neto": r["precio_neto"], "total_neto": r["total_neto"]})
        if cambio:
            nueva = _clave(ln["descripcion"])
            con.execute("UPDATE factura_linea SET descripcion=?, texto=?, cantidad=?, precio_neto=? WHERE rowid=?",
                        (nueva, ln["descripcion"], ln["cantidad"], ln["precio_neto"], r["rowid"]))
            con.execute("UPDATE OR IGNORE vinculo SET clave=? WHERE rut=? AND clave=?", (nueva, r["rut"], r["descripcion"]))


def _m6(con):
    """Stock contado (FUDO). Los insumos de sándwiches ya venían con factura (Comercial Los Lagos) desde julio 2026:
    el estimado «sin factura» los contaba dos veces."""
    con.executescript("""
    CREATE TABLE IF NOT EXISTS stock_conteo(fecha TEXT NOT NULL, producto TEXT NOT NULL, cantidad REAL NOT NULL,
      minimo REAL, corte TEXT NOT NULL, PRIMARY KEY(fecha, producto));
    """)
    con.execute("UPDATE costo_fijo SET hasta='2026-06' WHERE estimado=1 AND nombre LIKE 'S_ndwiches%' AND COALESCE(hasta,'9999') > '2026-06'")


def _m7(con):
    """Llegadas de productos sin factura propia (por ejemplo, los sándwiches que se traen hechos)."""
    con.executescript("""
    CREATE TABLE IF NOT EXISTS stock_entrada(id INTEGER PRIMARY KEY, fecha TEXT NOT NULL, producto TEXT NOT NULL,
      cantidad REAL NOT NULL, nota TEXT, origen TEXT, creado TEXT);
    ALTER TABLE stock_conteo ADD COLUMN creado TEXT;
    """)


def _m8(con):
    """Hora en que el bot guardó cada factura (para ordenarla contra un conteo de stock del mismo día)."""
    con.execute("ALTER TABLE compra ADD COLUMN creado TEXT")


def _m9(con):
    """Vitrina (lo que se saca del congelador, con su vida útil) y ajustes del pedido sugerido por producto."""
    con.executescript("""
    CREATE TABLE IF NOT EXISTS vitrina(id INTEGER PRIMARY KEY, fecha TEXT NOT NULL, producto TEXT NOT NULL, cantidad REAL NOT NULL,
      tipo TEXT NOT NULL DEFAULT 'saca', origen TEXT, creado TEXT);
    CREATE TABLE IF NOT EXISTS producto_stock(producto TEXT PRIMARY KEY, vida INTEGER, objetivo REAL, proveedor TEXT);
    """)


def _m10(con):
    """Origen de cada conteo: el archivo de stock de FUDO (reemplaza todo) o un ajuste de un producto por el bot."""
    con.execute("ALTER TABLE stock_conteo ADD COLUMN origen TEXT")
    con.execute("UPDATE stock_conteo SET origen = CASE WHEN fecha IN (SELECT fecha FROM stock_conteo GROUP BY fecha "
                "HAVING COUNT(*) >= 5) THEN 'archivo' ELSE 'ajuste' END")


def _m11(con):
    """Los pagos a personas sin contrato (Tupaj) pasan a ser un gasto fijo del estado de resultados."""
    from .web_util import sincronizar_pagos
    sincronizar_pagos(con)


def _m12(con):
    """Los sándwiches los trae hechos el suegro, sin factura propia: quedan marcados así para el stock y los pedidos."""
    con.execute("INSERT OR IGNORE INTO producto_stock(producto) SELECT DISTINCT producto FROM stock_conteo WHERE producto IN "
                "(SELECT producto FROM venta_producto WHERE categoria LIKE '%andwich%')")
    con.execute("UPDATE producto_stock SET proveedor='SIN_FACTURA' WHERE proveedor IS NULL AND producto IN "
                "(SELECT producto FROM venta_producto WHERE categoria LIKE '%andwich%')")


def _m13(con):
    """La venta pasa a ser lo cobrado: los descuentos de cada día (lista menos medios de pago) quedan como hora -1."""
    from .importers.fudo_report import registrar_descuentos
    registrar_descuentos(con)


def _m14(con):
    """Filas de FUDO sin nombre de producto («-»): no son un producto de la carta."""
    con.execute("DELETE FROM venta_producto WHERE TRIM(producto) IN ('', '-', 'None')")


def _m15(con):
    """Facturas guardadas con un RUT mal leído («K»): pasan al RUT del proveedor con la misma razón social.
    Después se recalculan todos los vínculos, para que la primera factura reemplace la carga inicial."""
    from .captura import rut_valido
    malos = [r[0] for r in con.execute("SELECT DISTINCT rut FROM compra") if not rut_valido(r[0])]
    for m in malos:
        razon = (con.execute("SELECT razon_social FROM compra WHERE rut=?", (m,)).fetchone() or [None])[0]
        bueno = con.execute("SELECT rut FROM compra WHERE razon_social=? AND rut<>?", (razon, m)).fetchall()
        bueno = [b[0] for b in bueno if rut_valido(b[0])]
        if not bueno:
            continue
        for t in ("factura_linea", "compra"):
            con.execute(f"UPDATE OR IGNORE {t} SET rut=? WHERE rut=?", (bueno[0], m))
            con.execute(f"DELETE FROM {t} WHERE rut=?", (m,))
        con.execute("UPDATE OR IGNORE vinculo SET rut=? WHERE rut=?", (bueno[0], m))
        con.execute("DELETE FROM vinculo WHERE rut=?", (m,))
        con.execute("DELETE FROM proveedor WHERE rut=?", (m,))
    from . import proveedores as PV
    for v in con.execute("SELECT rut, clave FROM vinculo").fetchall():
        PV.recalcular(con, v[0], v[1])


def _m16(con):
    con.execute("CREATE TABLE IF NOT EXISTS producto_alias(viejo TEXT PRIMARY KEY, nuevo TEXT NOT NULL)")


def _m17(con):
    """Memoria del negocio: eventos, clima y bitácora de decisiones."""
    con.executescript("""
    CREATE TABLE IF NOT EXISTS calendario(id INTEGER PRIMARY KEY, fecha TEXT NOT NULL, hasta TEXT, nombre TEXT NOT NULL, tipo TEXT NOT NULL,
        nota TEXT, medir TEXT, origen TEXT, creado TEXT);
    CREATE INDEX IF NOT EXISTS ix_calendario_fecha ON calendario(fecha);
    CREATE TABLE IF NOT EXISTS clima(fecha TEXT PRIMARY KEY, tmax REAL, tmin REAL, lluvia REAL, codigo INTEGER, fuente TEXT);
    CREATE TABLE IF NOT EXISTS decision(id INTEGER PRIMARY KEY, fecha TEXT NOT NULL, que TEXT NOT NULL, por_que TEXT, quien TEXT,
        esperado TEXT, revisar TEXT, resultado TEXT, estado TEXT DEFAULT 'decidida', origen TEXT, creado TEXT);
    """)
    ahora = "2026-12-06T00:00:00"
    con.executemany("INSERT INTO calendario(fecha,hasta,nombre,tipo,nota,medir,origen,creado) VALUES (?,?,?,?,?,?,?,?)", [
        ("2026-12-11", None, "Aniversario Lazzy (2026)", "propio", "Evento de filtrados y música en vivo", "filtrad", "plan", ahora),
        ("2026-05-01", "2026-05-31", "Mes viral (TikTok de un cliente)", "hito", "Un cliente anónimo publicó en TikTok", None, "plan", ahora)])
    con.executemany("INSERT INTO decision(fecha,que,por_que,quien,esperado,revisar,estado,origen,creado) VALUES (?,?,?,?,?,?,?,?,?)", [
        ("2026-12-05", "Foco solo en el local, sin delivery", "Se probó 2 años: casi no salían pedidos y costaba extra en FUDO",
         "Guille", None, None, "decidida", "plan", ahora),
        ("2026-12-05", "Anuncios: $50.000 al mes, partiendo por Google", "Instagram lo maneja Guille por eventos",
         "Guille", "Medir el costo de cada «cómo llegar»", "2027-02-28", "decidida", "plan", ahora),
        ("2026-12-05", "Descuento «Vecinos» separado del de fidelidad en FUDO", "Para medir cada uno por separado",
         "Guille", None, None, "hecha", "plan", ahora),
        ("2026-12-05", "Tarjeta digital: 8 sellos, 2 de regalo al inscribirse, galleta en el 4°, café gratis en el 8°",
         "Estudios de fidelidad (plan, Etapa 7)", "Guille", "Al 2° mes, 1 de cada 5 llega al café gratis", None, "decidida", "plan", ahora),
        ("2026-12-11", "Aniversario: evento de filtrados y música en vivo", None, "Guille",
         "Vender más que un viernes normal y más filtrados", "2026-12-15", "decidida", "plan", ahora)])


def _m18(con):
    """El mes viral fue mayo 2026, no agosto."""
    con.execute("UPDATE calendario SET fecha='2026-05-01', hasta='2026-05-31' WHERE nombre LIKE 'Mes viral%'")
    con.execute("UPDATE parametro SET valor=replace(valor, 'Agosto 2026 fue un mes viral por un TikTok de un cliente.', "
                "'Mayo 2026 fue el mes viral (un TikTok de un cliente): $4,72M sin IVA, el mejor del año.') WHERE clave='ficha_negocio'")


def _m19(con):
    """Asesor: conversaciones, uso y costo de la IA, informes semanales, aprendizajes y propuestas."""
    con.executescript("""
    CREATE TABLE IF NOT EXISTS asesor_msg(id INTEGER PRIMARY KEY, chat_id INTEGER, rol TEXT, texto TEXT, creado TEXT);
    CREATE INDEX IF NOT EXISTS ix_asesor_msg ON asesor_msg(chat_id, id);
    CREATE TABLE IF NOT EXISTS asesor_uso(id INTEGER PRIMARY KEY, fecha TEXT, usuario TEXT, tipo TEXT, modelo TEXT,
        entrada INTEGER, salida INTEGER, cache_lect INTEGER, cache_escr INTEGER, usd REAL);
    CREATE TABLE IF NOT EXISTS asesor_informe(id INTEGER PRIMARY KEY, fecha TEXT, semana TEXT, texto TEXT, modelo TEXT, usd REAL, enviado TEXT);
    CREATE TABLE IF NOT EXISTS aprendizaje(id INTEGER PRIMARY KEY, fecha TEXT, texto TEXT, origen TEXT);
    """)
    for col in ("impacto INTEGER", "como_medir TEXT", "calificacion TEXT"):
        try:
            con.execute(f"ALTER TABLE decision ADD COLUMN {col}")
        except Exception:
            pass


def _m20(con):
    """Memoria del asesor en archivos y resumen de cada conversación."""
    con.executescript("""
    CREATE TABLE IF NOT EXISTS memoria(ruta TEXT PRIMARY KEY, contenido TEXT NOT NULL, actualizado TEXT, por TEXT);
    CREATE TABLE IF NOT EXISTS memoria_hist(id INTEGER PRIMARY KEY, ruta TEXT, contenido TEXT, fecha TEXT, por TEXT);
    CREATE TABLE IF NOT EXISTS asesor_resumen(chat_id INTEGER PRIMARY KEY, texto TEXT, hasta_id INTEGER, actualizado TEXT);
    """)
    from .contexto import FICHA
    r = con.execute("SELECT valor FROM parametro WHERE clave='ficha_negocio'").fetchone()
    ficha = r[0] if r else FICHA
    negocio, _, comp = ficha.partition("Competencia (")
    comp = ("Competencia (" + comp) if comp else "Competencia: por completar."
    ap = [f"- {x[0]}: {x[1]}" for x in con.execute("SELECT fecha, texto FROM aprendizaje ORDER BY id")]
    archivos = {
        "negocio.md": negocio.strip(),
        "estrategia.md": """Meta 2027: $6.000.000 al mes con IVA en diciembre 2027 (= $5,04M sin IVA) y ganancia de 25% de la venta sin IVA (el 10% mejor de las cafeterías). Metas mes a mes cargadas en el panel (dic 2026: $3,8M sin IVA).
Palancas (nov 2026 -> meta): ventas al día 21,4 -> 26; promedio por venta $8.450 -> $9.100; costo de lo vendido 44-46% -> 35%; sueldos ~37% de la venta (bajar en % al crecer, no recortar).
Hoy: noviembre 2026 dejó ~6% de ganancia. Bajar el costo de lo vendido vale casi lo mismo que crecer la venta.
Foco: solo el local (sin delivery). Anuncios $50.000 al mes. Instagram por eventos (Guille).
Prioridades del primer trimestre 2027 (propuestas, a validar): 1) explotar las fechas especiales (venden 2 a 5 veces un día normal); 2) precio del latte y cappuccino ($3.490, la competencia cercana cobra $4.000); 3) costo de la pastelería (Torta Chocolate Manjar 18% de margen, Tiramisú 23%); 4) tarjeta de fidelidad digital (Etapa 7).""",
        "competencia.md": comp.strip(),
        "funciono-y-no.md": """Funcionó:
- Fechas especiales contra un día normal: aniversario 2025 +204%, San Valentín 2026 +436%, Día del Café 2026 +115%, Halloween 2026 +50%.
- Mayo 2026: mes viral por un TikTok de un cliente ($4,72M sin IVA, el mejor del año).
- Anuncios en la franja 14:00-16:00 (la más floja): la subieron 43%. Promocionar los sándwiches los hizo crecer mucho.
No funcionó:
- Delivery durante 2 años: casi no salían pedidos y costaba extra en FUDO.
- Subir el NY Roll: vendió bastante menos después del alza (el ticket es sensible a los precios).""" + ("\n" + "\n".join(ap) if ap else ""),
        "personas.md": """Guille: dueño. Decide lo grande y ejecuta en FUDO, Google e Instagram. No saca sueldo del café: la ganancia es su retorno. Quiere honestidad total, directo, sin complacer ("esto son negocios"), respuestas cortas y con números, y preguntas de sí o no cuando algo depende de él.
Javi: encargada del local, con sueldo, lunes a viernes de 9:00 a 16:30. Ejecuta en el local (vitrina, historias, pedidos, facturas por el bot de operación). Las dos personas siempre se enteran de todo.
Tupaj: tarde (16:30 a 21:30) y sábado. No usa bots; solo escaneará tarjetas de fidelidad.""",
        "rechazos.md": "- Delivery (2024-2026): descartado, no se vende café a domicilio en esta zona y FUDO cobra extra. No volver a proponerlo.",
        "mejoras-tecnicas.md": """- Conectar la API de FUDO (plan Pro): ventas, stock y vitrina solos. Esperando respuesta de FUDO.
- Costos sin factura con detalle: vasos, tapas, chocolate, azúcar, hielo (precios de la carga inicial). Agua Vital y Panqueque Naranja sin costo.
- Salsas de Pomona (Valea) y goma con precio estimado ($8.000 y $2.000 el litro): falta la boleta real.
- ACME SPA ($45.698, 30/11/2026): factura sin detalle; nadie sabe qué es.""",
    }
    for ruta, t in archivos.items():
        con.execute("INSERT OR IGNORE INTO memoria(ruta,contenido,actualizado,por) VALUES (?,?,?,?)", (ruta, t, "2026-12-06T00:00:00", "inicio"))


def _m21(con):
    """Tareas que salen de una decisión aprobada (las manda el bot de operación con botón «Hecho»)."""
    con.executescript("""
    CREATE TABLE IF NOT EXISTS tarea(id INTEGER PRIMARY KEY, decision_id INTEGER, para TEXT, texto TEXT, estado TEXT DEFAULT 'pendiente',
        creado TEXT, enviado TEXT, hecho TEXT);
    """)


def _m22(con):
    """Registro de cada herramienta que usa el asesor (qué consultó, qué escribió, qué propuso)."""
    con.execute("CREATE TABLE IF NOT EXISTS asesor_accion(id INTEGER PRIMARY KEY, fecha TEXT, usuario TEXT, herramienta TEXT, entrada TEXT, resultado TEXT)")


def _m23(con):
    """Señales de negocio para que el asesor las analice, y recordatorio de tareas sin «Hecho»."""
    con.execute("CREATE TABLE IF NOT EXISTS asesor_senal(id INTEGER PRIMARY KEY, fecha TEXT, texto TEXT, procesada TEXT)")
    try:
        con.execute("ALTER TABLE tarea ADD COLUMN recordado TEXT")
    except Exception:
        pass


def _m24(con):
    """Preguntas al asesor desde el chat del panel: corren en segundo plano y el navegador consulta su avance."""
    con.execute("CREATE TABLE IF NOT EXISTS asesor_trabajo(id TEXT PRIMARY KEY, usuario TEXT, chat_id INTEGER, estado TEXT, pasos TEXT, "
                "respuesta TEXT, creado TEXT, terminado TEXT)")


def _m25(con):
    """Datos que llegan por la API de FUDO, tal como vienen (se comparan con los Excel antes de ser la fuente oficial)."""
    con.executescript("""
    CREATE TABLE IF NOT EXISTS fudo_venta(id INTEGER PRIMARY KEY, creado TEXT, cerrado TEXT, fecha TEXT, hora INTEGER, estado TEXT, tipo TEXT,
        total REAL, personas INTEGER, cliente_id INTEGER, json TEXT, sincronizado TEXT);
    CREATE INDEX IF NOT EXISTS ix_fudo_venta_fecha ON fudo_venta(fecha);
    CREATE TABLE IF NOT EXISTS fudo_item(id INTEGER PRIMARY KEY, venta_id INTEGER, producto_id INTEGER, producto TEXT, categoria TEXT,
        cantidad REAL, precio REAL, cancelado INTEGER, creado TEXT);
    CREATE INDEX IF NOT EXISTS ix_fudo_item_venta ON fudo_item(venta_id);
    CREATE TABLE IF NOT EXISTS fudo_pago(id INTEGER PRIMARY KEY, venta_id INTEGER, medio TEXT, monto REAL, cancelado INTEGER);
    CREATE TABLE IF NOT EXISTS fudo_descuento(id INTEGER PRIMARY KEY, venta_id INTEGER, item_id INTEGER, monto REAL, porcentaje REAL, cancelado INTEGER);
    CREATE TABLE IF NOT EXISTS fudo_producto(id INTEGER PRIMARY KEY, nombre TEXT, categoria TEXT, precio REAL, costo REAL, stock REAL,
        stock_min REAL, control_stock INTEGER, activo INTEGER, actualizado TEXT);
    CREATE TABLE IF NOT EXISTS fudo_stock_foto(fecha TEXT, producto_id INTEGER, producto TEXT, stock REAL, PRIMARY KEY(fecha, producto_id));
    """)


def _m26(con):
    try:
        con.execute("ALTER TABLE fudo_item ADD COLUMN padre_id INTEGER")
    except Exception:
        pass


def _m27(con):
    """Facturas que juntan productos («barras veganas» = vegansitos + barras): la línea queda marcada como mixta y en cada
    factura Javi dice cuántos llegaron de cada uno. Líneas que no van al stock: no se vuelve a preguntar."""
    con.executescript("""
    CREATE TABLE IF NOT EXISTS vinculo_mixto(rut TEXT NOT NULL, clave TEXT NOT NULL, productos TEXT NOT NULL, PRIMARY KEY(rut, clave));
    CREATE TABLE IF NOT EXISTS factura_reparto(tipo_doc INTEGER NOT NULL, rut TEXT NOT NULL, folio INTEGER NOT NULL, clave TEXT NOT NULL,
        producto TEXT NOT NULL, cantidad REAL NOT NULL, creado TEXT, PRIMARY KEY(tipo_doc, rut, folio, clave, producto));
    CREATE TABLE IF NOT EXISTS linea_sin_stock(rut TEXT NOT NULL, clave TEXT NOT NULL, PRIMARY KEY(rut, clave));
    """)
    for patron, prods in (("%BARRAS VEGANAS%", ["Vegansito", "Barra Chocolate Frambuesa"]),
                          ("%TARTAS VEG%", ["Tarta Chocoberries", "Tarta Frambuesa"])):
        for v in con.execute("SELECT rut, clave FROM vinculo WHERE tipo='producto' AND UPPER(clave) LIKE ?", (patron,)).fetchall():
            con.execute("INSERT OR IGNORE INTO vinculo_mixto VALUES (?,?,?)", (v["rut"], v["clave"], "|".join(prods)))


def _m28(con):
    """Avisos para una persona (javi o guille) y con botones."""
    for col in ("para TEXT", "botones TEXT"):
        try:
            con.execute(f"ALTER TABLE notificacion ADD COLUMN {col}")
        except Exception:
            pass


MIGRACIONES = [_m1, _m2, _m3, _m4, _m5, _m6, _m7, _m8, _m9, _m10, _m11, _m12, _m13, _m14, _m15, _m16, _m17, _m18, _m19, _m20, _m21, _m22, _m23, _m24, _m25, _m26, _m27, _m28]


def migrar(con):
    v = con.execute("PRAGMA user_version").fetchone()[0]
    for i, m in enumerate(MIGRACIONES[v:], start=v + 1):
        m(con)
        con.execute(f"PRAGMA user_version = {i}")
        con.commit()


def connect(path="data/lazzy.db"):
    if path != ":memory:":
        Path(path).parent.mkdir(parents=True, exist_ok=True)
    con = sqlite3.connect(path, check_same_thread=False)
    con.row_factory = sqlite3.Row
    con.execute("PRAGMA journal_mode=WAL") if path != ":memory:" else None
    con.executescript(SCHEMA)
    migrar(con)
    return con


def mes_rango(periodo):
    """'2026-12' -> ('2026-12-01', '2027-01-01'): sirve para consultas por fecha que usan el índice."""
    y, m = int(periodo[:4]), int(periodo[5:7])
    y2, m2 = (y + 1, 1) if m == 12 else (y, m + 1)
    return f"{y}-{m:02d}-01", f"{y2}-{m2:02d}-01"
