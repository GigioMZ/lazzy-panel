"""Bot de Telegram del asesor. Corre en un hilo dentro del proceso del bot de operación: basta con pegar su token en el panel.
Lo usan solo los Telegram ya vinculados (Guille y Javi), por privado o en un grupo activado con /grupo.
Cada mensaje se atiende en paralelo (una pregunta larga no bloquea a la otra persona), en orden dentro de cada chat."""
import base64
import logging
import re
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta
from zoneinfo import ZoneInfo

from . import asesor as AS
from .db import connect

log = logging.getLogger("lazzy.asesor")
ZONA = ZoneInfo("America/Santiago")

AYUDA = """Soy el asesor de Lazzy. Háblame como a un gerente: pregunta, discute, pide análisis. Recuerdo nuestras conversaciones y lo
que vamos decidiendo. Te voy a decir la verdad aunque no te guste: es mi trabajo.

Por ejemplo:
• "¿Por qué el martes vendimos menos?"
• "¿Conviene subir el latte a $3.790?"
• "¿Qué pastel dejo de pedir?"
• Una foto de la carta de otro café: "compáralo con la nuestra".

Si algo vale la pena cambiar, te lo propongo con botones. Cuando Guille aprueba, le llega la tarea a quien corresponda y en la
fecha de revisión mido si funcionó.

/fondo + pregunta: lo pienso con más tiempo (decisiones grandes).
/informe: el informe de la semana ahora.
/nuevo: empezar un tema de cero en este chat.
/gasto: cuánto se ha gastado este mes.
/grupo: dentro de un grupo, lo activa para informes y propuestas.

En un grupo respondo solo si me nombras, me respondes un mensaje o usas un comando."""

FONDO = re.compile(r"^\s*/(?:fondo|a_fondo)(?:@\w+)?\s*|^\s*/a\s+fondo\s*", re.I)
MAX_ARCHIVO = 8 * 1024 * 1024


def rol(usuario):
    return "javi" if "javi" in (usuario or "").lower() else "guille"


class Asesor:
    def __init__(self, con, tg, nombre="", db=None):
        self.con, self.tg, self.nombre, self.db = con, tg, nombre, db
        self.local = threading.local()
        self.candados = {}
        self.en_agenda = threading.Lock()

    def c(self):
        """Cada hilo usa su propia conexión a la base."""
        if not self.db:
            return self.con
        if not getattr(self.local, "con", None):
            self.local.con = connect(self.db)
        return self.local.con

    def candado(self, chat_id):
        return self.candados.setdefault(chat_id, threading.Lock())

    def usuario_de(self, user_id):
        r = self.c().execute("SELECT usuario FROM telegram_chat WHERE chat_id=?", (user_id,)).fetchone()
        return r["usuario"] if r else None

    def grupo(self):
        r = self.c().execute("SELECT valor FROM parametro WHERE clave='asesor_grupo'").fetchone()
        return int(r[0]) if r and r[0] else None

    def sombra(self):
        r = self.c().execute("SELECT valor FROM parametro WHERE clave='asesor_sombra'").fetchone()
        return (r[0] if r else "1") == "1"

    def destinos(self, solo_guille=False):
        chats = self.c().execute("SELECT chat_id, usuario FROM telegram_chat").fetchall()
        if self.sombra() or solo_guille:
            return [c["chat_id"] for c in chats if rol(c["usuario"]) == "guille"]
        g = self.grupo()
        return [g] if g else [c["chat_id"] for c in chats]

    # ---------- mensajes ----------
    def procesar(self, upd):
        if "callback_query" in upd:
            return self.boton(upd["callback_query"])
        m = upd.get("message")
        if not m:
            return
        chat = m["chat"]
        usuario = self.usuario_de((m.get("from") or {}).get("id"))
        texto = (m.get("text") or m.get("caption") or "").strip()
        privado = chat.get("type") == "private"
        if not usuario:
            if privado:
                self.tg.enviar(chat["id"], "Este bot es privado. Primero vincula tu Telegram con el bot de operación desde el panel (Bot de Telegram).")
            return
        if not privado:
            nombrado = self.nombre and f"@{self.nombre.lower()}" in texto.lower()
            resp = ((m.get("reply_to_message") or {}).get("from") or {}).get("username", "").lower() == (self.nombre or "").lower()
            if not (texto.startswith("/") or nombrado or resp):
                return
            if self.nombre:
                texto = re.sub(rf"@{re.escape(self.nombre)}", "", texto, flags=re.I).strip()
        cmd = texto.split()[0].split("@")[0].lower() if texto.startswith("/") else ""
        if cmd in ("/start", "/ayuda", "/help"):
            return self.tg.enviar(chat["id"], AYUDA)
        if cmd == "/nuevo":
            AS.olvidar(self.c(), chat["id"])
            return self.tg.enviar(chat["id"], "Listo, tema nuevo. Lo anterior sigue en mi memoria y lo puedo buscar si lo necesitas.")
        if cmd == "/gasto":
            u = AS.resumen_uso(self.c())
            return self.tg.enviar(chat["id"], f"Este mes: US${u['usd']:.2f} de US${u['tope']:.0f} ({u['n']} consultas).".replace(".", ",", 1))
        if cmd == "/grupo":
            if privado:
                return self.tg.enviar(chat["id"], "Usa /grupo dentro del grupo «Dirección Lazzy» después de agregarme.")
            self.c().execute("INSERT OR REPLACE INTO parametro VALUES ('asesor_grupo', ?)", (str(chat["id"]),))
            self.c().commit()
            extra = " Por ahora estoy en modo de prueba: los informes le llegan solo a Guille hasta que lo cambie en el panel." if self.sombra() else ""
            return self.tg.enviar(chat["id"], "Listo: este grupo recibe los informes y las propuestas." + extra)
        if cmd == "/informe":
            return self.responder(chat["id"], None, usuario, informe=True)
        modo = "normal"
        if FONDO.match(texto):
            texto, modo = FONDO.sub("", texto).strip(), "fondo"
        elif cmd:
            return self.tg.enviar(chat["id"], "No conozco ese comando. /ayuda para ver lo que puedo hacer.")
        adjuntos = self.adjuntos(m)
        if adjuntos is None:
            return self.tg.enviar(chat["id"], "Puedo leer fotos y PDF (hasta 8 MB). Ese archivo no lo puedo abrir.")
        if not texto and not adjuntos:
            return self.tg.enviar(chat["id"], "Escribe la pregunta, por ejemplo: /fondo ¿abrimos los sábados en la tarde?" if modo == "fondo" else AYUDA)
        if adjuntos and not texto:
            texto = "Te mando esto. Dime qué ves y qué significa para Lazzy, con números si aplica."
        return self.responder(chat["id"], texto, usuario, modo=modo, adjuntos=adjuntos)

    def adjuntos(self, m):
        """Fotos y PDF como bloques para el modelo. [] si no hay; None si hay un archivo que no se puede leer."""
        try:
            if m.get("photo"):
                f = max(m["photo"], key=lambda p: p.get("file_size", 0))
                datos = self.tg.bajar(f["file_id"])
                return [{"type": "image", "source": {"type": "base64", "media_type": "image/jpeg", "data": base64.b64encode(datos).decode()}}]
            d = m.get("document")
            if d:
                tipo = d.get("mime_type", "")
                if d.get("file_size", 0) > MAX_ARCHIVO or tipo not in ("application/pdf", "image/jpeg", "image/png", "image/webp"):
                    return None
                datos = base64.b64encode(self.tg.bajar(d["file_id"])).decode()
                clase = "document" if tipo == "application/pdf" else "image"
                return [{"type": clase, "source": {"type": "base64", "media_type": tipo, "data": datos}}]
        except Exception:
            log.exception("asesor: no se pudo bajar el archivo")
            return None
        return []

    def responder(self, chat_id, texto, usuario, modo="normal", informe=False, adjuntos=None):
        with self.candado(chat_id):
            espera = self.tg.enviar(chat_id, "⏳ Armando el informe (puede tardar un par de minutos)…" if informe else
                                    "⏳ Pensándolo a fondo…" if modo == "fondo" else "⏳ Revisando…")
            try:
                r = AS.informe(self.c()) if informe else AS.preguntar(self.c(), texto, chat_id=chat_id, usuario=usuario, modo=modo,
                                                                     adjuntos=adjuntos)
            except AS.ErrorAsesor as e:
                return self.tg.editar(chat_id, espera["message_id"], f"No pude responder: {e}")
            except Exception:
                log.exception("asesor")
                return self.tg.editar(chat_id, espera["message_id"], "Algo falló al responder. Inténtalo de nuevo en un rato.")
            self.largo(chat_id, r["texto"], espera["message_id"])
            self.mandar_propuestas(r["propuestas"], [chat_id])
            if r.get("aviso"):
                self.tg.enviar(chat_id, r["aviso"])

    def largo(self, chat_id, texto, editar=None):
        """Telegram corta a 4.096 caracteres: los textos largos van en varias partes."""
        partes, t = [], texto
        while t:
            if len(t) <= 3900:
                partes.append(t)
                break
            i = t.rfind("\n", 0, 3900)
            i = i if i > 1500 else 3900
            partes.append(t[:i])
            t = t[i:].lstrip()
        for n, p in enumerate(partes):
            if n == 0 and editar:
                self.tg.editar(chat_id, editar, p)
            else:
                self.tg.enviar(chat_id, p)

    def mandar_propuestas(self, ids, chats):
        for i in ids:
            t = AS.texto_propuesta(self.c(), i)
            for c in chats:
                self.tg.enviar(c, t, AS.botones_propuesta(i))

    def boton(self, q):
        self.tg("answerCallbackQuery", callback_query_id=q["id"])
        usuario = self.usuario_de((q.get("from") or {}).get("id"))
        m = q.get("message") or {}
        partes = (q.get("data") or "").split(":")
        if not usuario or len(partes) != 3 or partes[0] not in ("ap", "mo"):
            return
        if rol(usuario) != "guille":
            return self.tg.enviar(m["chat"]["id"], "Las propuestas las aprueba Guille.")
        i, acc = int(partes[1]), partes[2]
        if partes[0] == "mo":
            nota = AS.motivo(self.c(), i, acc, usuario)
            if nota:
                self.tg.editar(m["chat"]["id"], m["message_id"], (m.get("text") or "") + "\n\n" + nota)
            return
        nota = AS.resolver(self.c(), i, acc, usuario)
        if not nota:
            return
        texto = (m.get("text") or "") + "\n\n" + nota
        if acc == "a":
            tareas = AS.tareas_de(self.c(), i)
            if tareas:
                quienes = sorted({AS.nombre(r["para"]) for r in self.c().execute(
                    f"SELECT para FROM tarea WHERE id IN ({','.join('?' * len(tareas))})", tareas)})
                texto += " La tarea le llega por el bot de operación a " + " y ".join(quienes) + "."
            self.tg.editar(m["chat"]["id"], m["message_id"], texto)
        elif acc == "d":
            self.tg.editar(m["chat"]["id"], m["message_id"], texto + "\n¿Por qué? Así no la vuelvo a proponer:", AS.botones_motivo(i))
        else:
            self.tg.editar(m["chat"]["id"], m["message_id"], texto, AS.botones_propuesta(i))

    # ---------- lo que hace solo ----------
    def hecho(self, clave, valor):
        r = self.c().execute("SELECT valor FROM parametro WHERE clave=?", (clave,)).fetchone()
        return bool(r and r[0] == valor)

    def marcar(self, clave, valor):
        self.c().execute("INSERT OR REPLACE INTO parametro VALUES (?, ?)", (clave, valor))
        self.c().commit()

    def avisar(self, titulo, r, solo_guille=False):
        destinos = self.destinos(solo_guille)
        for ch in destinos:
            self.largo(ch, f"{titulo}\n\n{r['texto']}")
        self.mandar_propuestas(r.get("propuestas", []), destinos)

    def agenda(self, ahora):
        """Informe del lunes, decisiones por evaluar, revisión mensual y campañas. Si algo falla, reintenta en 30 minutos."""
        if not self.en_agenda.acquire(blocking=False):      # la anterior sigue corriendo (un informe largo)
            return
        try:
            self._intentar(ahora)
        finally:
            self.en_agenda.release()

    def _intentar(self, ahora):
        ult = (self.c().execute("SELECT valor FROM parametro WHERE clave='asesor_intento'").fetchone() or [""])[0]
        if ult and (ahora.replace(tzinfo=None) - datetime.fromisoformat(ult)).total_seconds() < 1800:
            return
        try:
            self._agenda(ahora, ahora.date())
        except Exception:
            self.marcar("asesor_intento", ahora.replace(tzinfo=None).isoformat(timespec="seconds"))
            raise

    def _agenda(self, ahora, hoy):
        con = self.c()
        t = AS.toca_informe(con, ahora)
        if t == "informe":
            r = AS.informe(con, hoy)
            self.avisar("📊 Informe de la semana", r)
            con.execute("UPDATE asesor_informe SET enviado=? WHERE semana=?", (datetime.now().isoformat(timespec="seconds"), AS.semana_clave(hoy)))
            con.commit()
        elif t == "pedir":
            for ch in self.destinos(solo_guille=True):
                self.tg.enviar(ch, "📊 Para el informe de la semana faltan las ventas de FUDO de algunos días de la semana pasada. "
                                   "Súbelas (Ventas y Productos) y lo mando apenas estén. No lo armo con datos incompletos.")
            self.marcar("asesor_pidio_datos", AS.semana_clave(hoy))
        if ahora.hour < 10:
            return
        h = hoy.isoformat()
        r = AS.analizar_senales(con, hoy=hoy)
        if r:
            self.avisar("📌 Algo que mirar", r)
        if not self.hecho("asesor_evaluo", h):
            for d in AS.por_evaluar(con, hoy):
                self.avisar(f"🔎 Resultado de la decisión #{d['id']}", AS.evaluar(con, d, hoy=hoy))
            self.marcar("asesor_evaluo", h)
        ant = (hoy.replace(day=1) - timedelta(days=1)).strftime("%Y-%m")
        if 5 <= hoy.day <= 12 and not self.hecho("asesor_mensual", ant):
            from . import finance as F
            if ant in F.periodos(con) and F.pnl_mes(con, ant, F.load_cfg(con))["tiene_compras"]:
                r = AS.preguntar(con, AS.MENSUAL.format(periodo=ant), modo="fondo", tipo="mensual", guardar=False, hoy=hoy)
                self.avisar(f"🧭 Revisión del mes ({ant})", r)
                self.marcar("asesor_mensual", ant)
        if not self.hecho("asesor_campanas", h):
            en21 = (hoy + timedelta(days=21)).isoformat()
            for e in con.execute("SELECT * FROM calendario WHERE fecha=? AND tipo IN ('propio','comercial')", (en21,)).fetchall():
                r = AS.preguntar(con, AS.CAMPANA.format(nombre=e["nombre"], fecha=e["fecha"], tipo=e["tipo"],
                                                        nota=f", {e['nota']}" if e["nota"] else ""), tipo="campana", guardar=False, hoy=hoy)
                self.avisar(f"📅 En 3 semanas: {e['nombre']}", r)
            self.marcar("asesor_campanas", h)


def correr(token, db):
    """Bucle del bot del asesor. Si algo falla (token, red), reintenta cada minuto: no se muere."""
    from .bot import Telegram
    while True:
        try:
            _correr(Telegram(token), db)
        except Exception:
            log.exception("asesor: se cayó; reinicio en 60 s")
            time.sleep(60)


def _correr(tg, db):
    nombre = tg("getMe")["username"]
    tg("setMyCommands", commands=[{"command": "fondo", "description": "Pregunta pensada a fondo"},
                                  {"command": "informe", "description": "El informe de la semana ahora"},
                                  {"command": "nuevo", "description": "Empezar un tema de cero"},
                                  {"command": "gasto", "description": "Cuánto se ha gastado este mes"},
                                  {"command": "grupo", "description": "Activar este grupo"},
                                  {"command": "ayuda", "description": "Qué puedo hacer"}])
    bot = Asesor(connect(db), tg, nombre, db=db)
    pool = ThreadPoolExecutor(max_workers=3, thread_name_prefix="asesor")
    offset, ultimo_agenda = None, 0.0
    log.info("asesor iniciado como @%s", nombre)
    while True:
        if time.time() - ultimo_agenda > 300:            # la agenda corre en paralelo, cada 5 minutos
            ultimo_agenda = time.time()
            pool.submit(_seguro, bot.agenda, datetime.now(ZONA))
        for u in tg("getUpdates", timeout=50, offset=offset, allowed_updates=["message", "callback_query"]):
            offset = u["update_id"] + 1
            pool.submit(_seguro, bot.procesar, u)


def _seguro(fn, *args):
    try:
        fn(*args)
    except Exception:
        log.exception("asesor: error en %s", getattr(fn, "__name__", fn))
