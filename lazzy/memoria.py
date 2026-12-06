"""Memoria del asesor en archivos de texto guardados en la base: el asesor los lee siempre y los mantiene él mismo
(como la herramienta de memoria de Claude). Guille y Javi los ven y los corrigen en el panel. Cada cambio queda en el
historial, con quién lo hizo."""
import re
from datetime import datetime

MAX = 6000                  # caracteres por archivo
TOTAL = 16000               # caracteres de memoria que entran en cada pregunta
INICIALES = {
    "negocio.md": "Quiénes somos, qué vendemos, horario, equipo, ubicación, tono de marca.",
    "estrategia.md": "Metas, palancas y en qué estamos este trimestre. Se revisa cada mes.",
    "competencia.md": "Cafés cercanos, sus precios y en qué nos diferenciamos.",
    "funciono-y-no.md": "Lo que se probó: qué funcionó y qué no, con números y fecha.",
    "personas.md": "Cómo trabajan Guille y Javi: qué les importa, cómo prefieren las respuestas, qué deciden.",
    "rechazos.md": "Ideas descartadas y por qué. No volver a proponerlas sin un dato nuevo.",
    "mejoras-tecnicas.md": "Problemas de datos y mejoras del panel o del bot para que Claude las construya.",
}
ORDEN = list(INICIALES)
RUTA = re.compile(r"^[a-z0-9][a-z0-9\-]{0,40}\.md$")


class ErrorMemoria(ValueError):
    pass


def _ruta(r):
    r = (r or "").strip().lstrip("/").lower()
    if r.startswith("memoria/"):
        r = r[8:]
    if not r.endswith(".md"):
        r += ".md"
    if not RUTA.match(r):
        raise ErrorMemoria("Nombre de archivo no válido: usa letras, números y guiones, por ejemplo «clientes.md».")
    return r


def leer(con, ruta):
    r = con.execute("SELECT contenido FROM memoria WHERE ruta=?", (_ruta(ruta),)).fetchone()
    return r[0] if r else None


def listar(con):
    rows = {r["ruta"]: dict(r) for r in con.execute("SELECT ruta, length(contenido) largo, actualizado, por FROM memoria")}
    return [rows[k] for k in ORDEN if k in rows] + [v for k, v in sorted(rows.items()) if k not in ORDEN]


def escribir(con, ruta, contenido, por="asesor"):
    ruta = _ruta(ruta)
    contenido = (contenido or "").strip()
    if len(contenido) > MAX:
        raise ErrorMemoria(f"El archivo quedaría de {len(contenido)} caracteres (máximo {MAX}). Resume o separa en otro archivo.")
    ahora = datetime.now().isoformat(timespec="seconds")
    viejo = leer(con, ruta)
    if viejo is not None:
        con.execute("INSERT INTO memoria_hist(ruta,contenido,fecha,por) VALUES (?,?,?,?)", (ruta, viejo, ahora, por))
    con.execute("INSERT OR REPLACE INTO memoria(ruta,contenido,actualizado,por) VALUES (?,?,?,?)", (ruta, contenido, ahora, por))
    con.commit()
    return ruta


def reemplazar(con, ruta, viejo, nuevo, por="asesor"):
    actual = leer(con, ruta)
    if actual is None:
        raise ErrorMemoria(f"No existe {ruta}.")
    n = actual.count(viejo) if viejo else 0
    if n != 1:
        raise ErrorMemoria("El texto a reemplazar no aparece" if n == 0 else f"El texto aparece {n} veces: usa un trozo más largo.")
    return escribir(con, ruta, actual.replace(viejo, nuevo), por)


def agregar(con, ruta, texto, por="asesor"):
    actual = leer(con, ruta) or ""
    return escribir(con, ruta, (actual.rstrip() + "\n" + texto.strip()).strip(), por)


def borrar(con, ruta, por="panel"):
    ruta = _ruta(ruta)
    viejo = leer(con, ruta)
    if viejo is not None:
        con.execute("INSERT INTO memoria_hist(ruta,contenido,fecha,por) VALUES (?,?,?,?)",
                    (ruta, viejo, datetime.now().isoformat(timespec="seconds"), por))
        con.execute("DELETE FROM memoria WHERE ruta=?", (ruta,))
        con.commit()


def todo(con):
    """Toda la memoria, en orden, para el contexto del asesor (con tope)."""
    partes, total = [], 0
    for f in listar(con):
        t = leer(con, f["ruta"]) or ""
        bloque = f"=== {f['ruta']} ===\n{t}\n"
        if total + len(bloque) > TOTAL:
            partes.append(f"=== {f['ruta']} === (no cabe; léelo con la herramienta memoria si lo necesitas)\n")
            continue
        partes.append(bloque)
        total += len(bloque)
    return "\n".join(partes)


def herramienta(con, args, por="asesor"):
    """La herramienta «memoria» del asesor: ver, crear, reemplazar, agregar."""
    cmd = args.get("comando")
    texto = args.get("texto") or args.get("contenido") or args.get("content") or ""
    try:
        if cmd in ("crear", "agregar") and not texto.strip():
            return {"error": "Falta el texto (parámetro «texto»). No se guardó nada."}
        if cmd == "ver":
            if not args.get("archivo"):
                return {"archivos": [f"{f['ruta']} ({f['largo']} caracteres)" for f in listar(con)]}
            t = leer(con, args["archivo"])
            return {"archivo": args["archivo"], "contenido": t} if t is not None else {"error": "No existe ese archivo."}
        if cmd == "crear":
            return {"ok": escribir(con, args["archivo"], texto, por)}
        if cmd == "reemplazar":
            if args.get("viejo") == args.get("nuevo"):
                return {"error": "«viejo» y «nuevo» son iguales: no cambia nada."}
            return {"ok": reemplazar(con, args["archivo"], args.get("viejo", ""), args.get("nuevo", ""), por)}
        if cmd == "agregar":
            return {"ok": agregar(con, args["archivo"], texto, por)}
        return {"error": "Comando desconocido: usa ver, crear, reemplazar o agregar."}
    except (ErrorMemoria, KeyError) as e:
        return {"error": str(e)}


HERRAMIENTA = {
    "name": "memoria",
    "description": "Tu memoria permanente del negocio, en archivos .md que lees en cada conversación (arriba en el contexto). "
    "Guarda ahí lo que tiene que sobrevivir: decisiones y su porqué, lo que funcionó o no (con números y fecha), lo que "
    "Guille o Javi te corrigieron o prefieren, ideas rechazadas y por qué, datos de la competencia, mejoras técnicas. "
    "No guardes cifras que se pueden volver a consultar en el panel. Escribe corto y con fecha. Comandos: ver (sin archivo "
    "lista los archivos), crear (archivo nuevo o reemplazo completo), reemplazar (cambia un trozo exacto), agregar (al final).",
    "input_schema": {"type": "object", "properties": {
        "comando": {"type": "string", "enum": ["ver", "crear", "reemplazar", "agregar"]},
        "archivo": {"type": "string", "description": "ej. estrategia.md"},
        "texto": {"type": "string"}, "viejo": {"type": "string"}, "nuevo": {"type": "string"}},
        "required": ["comando"]}}
