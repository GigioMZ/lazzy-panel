"""Bot de Telegram del asesor. Corre en un hilo dentro del proceso del bot de operación (no hay que instalar nada en el
servidor): basta con pegar su token en el panel. Lo usan solo los Telegram ya vinculados (Guille y Javi), por privado o
en un grupo que uno de ellos active con /grupo."""
import logging
import re
import time
from datetime import datetime
from zoneinfo import ZoneInfo

from . import asesor as AS
from .db import connect

log = logging.getLogger("lazzy.asesor")
ZONA = ZoneInfo("America/Santiago")

AYUDA = """Soy el asesor de Lazzy. Pregúntame lo que quieras sobre el café y te respondo con los datos del panel:

• "¿Por qué el martes vendimos menos?"
• "¿Conviene subir el latte a $3.790?"
• "¿Qué pastel deberíamos dejar de pedir?"
• "Arma la campaña del Día de la Madre"

Si veo algo que vale la pena cambiar, te lo propongo con botones para aprobar o descartar.

/fondo seguido de la pregunta: la pienso con el modelo más potente (para decisiones grandes).
/informe: el informe de la semana ahora (sale solo los lunes).
/nuevo: empiezo una conversación nueva (olvido lo anterior de este chat).
/gasto: cuánto se ha gastado este mes en el asesor.
/grupo: dentro de un grupo, lo activa para que reciba informes y propuestas.

En un grupo respondo solo si me nombras, me respondes un mensaje o usas un comando."""

FONDO = re.compile(r"^\s*/(?:fondo|a_fondo)(?:@\w+)?\s*|^\s*/a\s+fondo\s*", re.I)


def rol(usuario):
    return "javi" if "javi" in (usuario or "").lower() else "guille"


class Asesor:
    def __init__(self, con, tg, nombre=""):
        self.con, self.tg, self.nombre = con, tg, nombre

    def usuario_de(self, user_id):
        r = self.con.execute("SELECT usuario FROM telegram_chat WHERE chat_id=?", (user_id,)).fetchone()
        return r["usuario"] if r else None

    def grupo(self):
        r = self.con.execute("SELECT valor FROM parametro WHERE clave='asesor_grupo'").fetchone()
        return int(r[0]) if r and r[0] else None

    def sombra(self):
        r = self.con.execute("SELECT valor FROM parametro WHERE clave='asesor_sombra'").fetchone()
        return (r[0] if r else "1") == "1"

    def destinos(self):
        """Informes y propuestas: en modo sombra solo a Guille; si no, al grupo (o a los dos por privado)."""
        chats = self.con.execute("SELECT chat_id, usuario FROM telegram_chat").fetchall()
        if self.sombra():
            return [c["chat_id"] for c in chats if rol(c["usuario"]) == "guille"]
        g = self.grupo()
        return [g] if g else [c["chat_id"] for c in chats]

    # ---------- mensajes ----------
    def procesar(self, upd):
        if "callback_query" in upd:
            return self.boton(upd["callback_query"])
        m = upd.get("message")
        if not m or not m.get("text"):
            return
        chat = m["chat"]
        de = (m.get("from") or {}).get("id")
        usuario = self.usuario_de(de)
        texto = m["text"].strip()
        privado = chat.get("type") == "private"
        if not usuario:
            if privado:
                self.tg.enviar(chat["id"], "Este bot es privado. Primero vincula tu Telegram con @lazzypanel_bot desde el panel (Bot de Telegram).")
            return
        if not privado:
            nombrado = self.nombre and f"@{self.nombre.lower()}" in texto.lower()
            respuesta = ((m.get("reply_to_message") or {}).get("from") or {}).get("username", "").lower() == self.nombre.lower()
            if not (texto.startswith("/") or nombrado or respuesta):
                return
            if self.nombre:
                texto = re.sub(rf"@{re.escape(self.nombre)}", "", texto, flags=re.I).strip()
        cmd = texto.split()[0].split("@")[0].lower() if texto.startswith("/") else ""
        if cmd in ("/start", "/ayuda", "/help"):
            return self.tg.enviar(chat["id"], AYUDA)
        if cmd == "/nuevo":
            AS.olvidar(self.con, chat["id"])
            return self.tg.enviar(chat["id"], "Listo, conversación nueva.")
        if cmd == "/gasto":
            u = AS.resumen_uso(self.con)
            return self.tg.enviar(chat["id"], f"Este mes: US${u['usd']:.2f} de US${u['tope']:.0f} ({u['n']} consultas).")
        if cmd == "/grupo":
            if privado:
                return self.tg.enviar(chat["id"], "Usa /grupo dentro del grupo «Dirección Lazzy» después de agregarme.")
            self.con.execute("INSERT OR REPLACE INTO parametro VALUES ('asesor_grupo', ?)", (str(chat["id"]),))
            self.con.commit()
            extra = " Por ahora estoy en modo de prueba: los informes le llegan solo a Guille hasta que lo apruebe en el panel." if self.sombra() else ""
            return self.tg.enviar(chat["id"], "Listo: este grupo recibe los informes y las propuestas." + extra)
        if cmd == "/informe":
            return self.responder(chat["id"], None, usuario, informe=True)
        modo = "normal"
        if FONDO.match(texto):
            texto, modo = FONDO.sub("", texto).strip(), "fondo"
            if not texto:
                return self.tg.enviar(chat["id"], "Escribe la pregunta después de /fondo, por ejemplo: /fondo ¿abrimos los sábados en la tarde?")
        elif cmd:
            return self.tg.enviar(chat["id"], "No conozco ese comando. /ayuda para ver lo que puedo hacer.")
        return self.responder(chat["id"], texto, usuario, modo=modo)

    def responder(self, chat_id, texto, usuario, modo="normal", informe=False):
        espera = self.tg.enviar(chat_id, "⏳ Revisando los datos…" if not informe else "⏳ Armando el informe (tarda un par de minutos)…")
        try:
            r = AS.informe(self.con) if informe else AS.preguntar(self.con, texto, chat_id=chat_id, usuario=usuario, modo=modo)
        except AS.ErrorAsesor as e:
            return self.tg.editar(chat_id, espera["message_id"], f"No pude responder: {e}")
        except Exception:
            log.exception("asesor")
            return self.tg.editar(chat_id, espera["message_id"], "Algo falló al responder. Inténtalo de nuevo en un rato.")
        self.tg.editar(chat_id, espera["message_id"], r["texto"])
        self.mandar_propuestas(r["propuestas"], [chat_id])
        if r.get("aviso"):
            self.tg.enviar(chat_id, r["aviso"])

    def mandar_propuestas(self, ids, chats):
        for i in ids:
            t = AS.texto_propuesta(self.con, i)
            for c in chats:
                self.tg.enviar(c, t, AS.botones_propuesta(i))

    def boton(self, q):
        self.tg("answerCallbackQuery", callback_query_id=q["id"])
        usuario = self.usuario_de((q.get("from") or {}).get("id"))
        m = q.get("message") or {}
        partes = (q.get("data") or "").split(":")
        if not usuario or len(partes) != 3 or partes[0] != "ap":
            return
        if rol(usuario) != "guille":
            return self.tg.enviar(m["chat"]["id"], "Las propuestas las aprueba Guille.")
        nota = AS.resolver(self.con, int(partes[1]), partes[2], usuario)
        if nota:
            self.tg.editar(m["chat"]["id"], m["message_id"], (m.get("text") or "") + "\n\n" + nota,
                           AS.botones_propuesta(int(partes[1])) if partes[2] == "l" else None)

    # ---------- informe de los lunes ----------
    def revisar_informe(self, ahora):
        if not AS.toca_informe(self.con, ahora):
            return
        ult = (self.con.execute("SELECT valor FROM parametro WHERE clave='asesor_intento_informe'").fetchone() or [""])[0]
        if ult and (ahora.replace(tzinfo=None) - datetime.fromisoformat(ult)).total_seconds() < 1800:
            return                      # si falló, reintenta cada 30 minutos, no en cada vuelta
        self.con.execute("INSERT OR REPLACE INTO parametro VALUES ('asesor_intento_informe', ?)",
                         (ahora.replace(tzinfo=None).isoformat(timespec="seconds"),))
        self.con.commit()
        r = AS.informe(self.con, ahora.date())
        destinos = self.destinos()
        for c in destinos:
            self.tg.enviar(c, "📊 Informe de la semana\n\n" + r["texto"])
        self.mandar_propuestas(r["propuestas"], destinos)
        self.con.execute("UPDATE asesor_informe SET enviado=? WHERE semana=?",
                         (datetime.now().isoformat(timespec="seconds"), AS.semana_clave(ahora.date())))
        self.con.commit()


def correr(token, db):
    """Bucle del bot del asesor (en su propio hilo y con su propia conexión)."""
    from .bot import Telegram
    con = connect(db)
    tg = Telegram(token)
    try:
        nombre = tg("getMe")["username"]
        tg("setMyCommands", commands=[{"command": "fondo", "description": "Pregunta pensada a fondo (modelo potente)"},
                                      {"command": "informe", "description": "El informe de la semana ahora"},
                                      {"command": "nuevo", "description": "Empezar una conversación nueva"},
                                      {"command": "gasto", "description": "Cuánto se ha gastado este mes"},
                                      {"command": "grupo", "description": "Activar este grupo"},
                                      {"command": "ayuda", "description": "Qué puedo hacer"}])
    except Exception:
        log.exception("asesor: el token no funciona")
        return
    bot = Asesor(con, tg, nombre)
    offset, espera = None, 1
    log.info("asesor iniciado como @%s", nombre)
    while True:
        try:
            try:
                bot.revisar_informe(datetime.now(ZONA))
            except Exception:
                log.exception("asesor: no se pudo mandar el informe")
            for u in tg("getUpdates", timeout=50, offset=offset, allowed_updates=["message", "callback_query"]):
                offset = u["update_id"] + 1
                try:
                    bot.procesar(u)
                except Exception:
                    log.exception("asesor: error procesando %s", u.get("update_id"))
            espera = 1
        except Exception:
            log.exception("asesor: error de conexión; reintento en %ss", espera)
            time.sleep(espera)
            espera = min(espera * 2, 60)
