import os
import re
from datetime import date, datetime, time, timedelta
from urllib.parse import quote
from zoneinfo import ZoneInfo

import psycopg
from psycopg.errors import ExclusionViolation
from psycopg.rows import dict_row
from dotenv import load_dotenv
from flask import Flask, jsonify, render_template, request

load_dotenv()

DATABASE_URL = os.environ["DATABASE_URL"]
# Respaldo opcional: se usa solo si un barbero no tiene número cargado en la tabla barberos
WHATSAPP_NUMBER = os.environ.get("WHATSAPP_NUMBER", "").strip()

TZ = ZoneInfo("America/Argentina/Buenos_Aires")

# Franjas de atención (lunes a domingo)
FRANJAS = [(time(9, 0), time(12, 0)), (time(15, 0), time(19, 0))]
PASO_MIN = 60          # un horario por hora: 9, 10, 11, 15, 16, 17 y 18
DIAS_ADELANTE = 30     # hasta cuántos días a futuro se puede reservar

app = Flask(__name__)


def get_conn():
    # prepare_threshold=None: obligatorio con el Transaction pooler de Supabase
    return psycopg.connect(DATABASE_URL, prepare_threshold=None, row_factory=dict_row)


def parse_fecha(texto):
    try:
        d = date.fromisoformat(texto)
    except (TypeError, ValueError):
        return None
    hoy = datetime.now(TZ).date()
    if d < hoy or d > hoy + timedelta(days=DIAS_ADELANTE):
        return None
    return d


def horarios_libres(d, duracion_min, ocupados):
    """Devuelve los datetime (con zona) de inicio posibles para el día d."""
    ahora = datetime.now(TZ)
    dur = timedelta(minutes=duracion_min)
    libres = []
    for desde, hasta in FRANJAS:
        cur = datetime.combine(d, desde, TZ)
        limite = datetime.combine(d, hasta, TZ)
        while cur + dur <= limite:
            fin = cur + dur
            solapa = any(o_ini < fin and o_fin > cur for o_ini, o_fin in ocupados)
            if cur > ahora and not solapa:
                libres.append(cur)
            cur += timedelta(minutes=PASO_MIN)
    return libres


def turnos_ocupados(conn, barbero_id, d):
    ini = datetime.combine(d, time.min, TZ)
    fin = ini + timedelta(days=1)
    filas = conn.execute(
        "select inicio, fin from turnos where barbero_id = %s and inicio < %s and fin > %s",
        (barbero_id, fin, ini),
    ).fetchall()
    return [(f["inicio"], f["fin"]) for f in filas]


@app.get("/")
def index():
    hoy = datetime.now(TZ).date()
    with get_conn() as conn:
        servicios = conn.execute(
            "select id, nombre, duracion_min, precio from servicios order by id"
        ).fetchall()
        barberos = conn.execute(
            "select id, nombre from barberos where activo order by id"
        ).fetchall()
    return render_template(
        "index.html",
        servicios=servicios,
        barberos=barberos,
        fecha_min=hoy.isoformat(),
        fecha_max=(hoy + timedelta(days=DIAS_ADELANTE)).isoformat(),
    )


@app.get("/api/disponibilidad")
def disponibilidad():
    d = parse_fecha(request.args.get("fecha"))
    try:
        barbero_id = int(request.args.get("barbero_id", ""))
        servicio_id = int(request.args.get("servicio_id", ""))
    except ValueError:
        return jsonify(error="Datos inválidos."), 400
    if d is None:
        return jsonify(error="Elegí una fecha entre hoy y los próximos 30 días."), 400

    with get_conn() as conn:
        servicio = conn.execute(
            "select duracion_min from servicios where id = %s", (servicio_id,)
        ).fetchone()
        if not servicio:
            return jsonify(error="Servicio inexistente."), 400
        ocupados = turnos_ocupados(conn, barbero_id, d)

    libres = horarios_libres(d, servicio["duracion_min"], ocupados)
    return jsonify(horarios=[h.strftime("%H:%M") for h in libres])


@app.post("/api/reservar")
def reservar():
    data = request.get_json(silent=True) or {}
    nombre = (data.get("nombre") or "").strip()[:80]
    telefono = re.sub(r"[^\d+]", "", data.get("telefono") or "")
    if len(nombre) < 2:
        return jsonify(error="Ingresá tu nombre."), 400
    if not 8 <= len(re.sub(r"\D", "", telefono)) <= 15:
        return jsonify(error="Ingresá un teléfono válido."), 400

    try:
        barbero_id = int(data.get("barbero_id"))
        servicio_id = int(data.get("servicio_id"))
        h, m = (int(x) for x in str(data.get("hora", "")).split(":"))
    except (TypeError, ValueError):
        return jsonify(error="Datos inválidos."), 400

    d = parse_fecha(data.get("fecha"))
    if d is None:
        return jsonify(error="Fecha inválida."), 400
    inicio = datetime.combine(d, time(h, m), TZ)

    with get_conn() as conn:
        servicio = conn.execute(
            "select nombre, duracion_min from servicios where id = %s", (servicio_id,)
        ).fetchone()
        barbero = conn.execute(
            "select nombre, whatsapp from barberos where id = %s and activo", (barbero_id,)
        ).fetchone()
        if not servicio or not barbero:
            return jsonify(error="Servicio o barbero inexistente."), 400

        ocupados = turnos_ocupados(conn, barbero_id, d)
        validos = horarios_libres(d, servicio["duracion_min"], ocupados)
        if inicio not in validos:
            return jsonify(error="Ese horario ya no está disponible. Elegí otro."), 409

        fin = inicio + timedelta(minutes=servicio["duracion_min"])
        try:
            fila = conn.execute(
                """insert into turnos (servicio_id, barbero_id, cliente_nombre, cliente_telefono, inicio, fin)
                   values (%s, %s, %s, %s, %s, %s) returning id""",
                (servicio_id, barbero_id, nombre, telefono, inicio, fin),
            ).fetchone()
        except ExclusionViolation:
            return jsonify(error="Ese horario se acaba de ocupar. Elegí otro."), 409

    mensaje = (
        f"Hola La Previa Barber! Reservé el turno #{fila['id']}: {servicio['nombre']} "
        f"con {barbero['nombre']} el {d.strftime('%d/%m/%Y')} a las {inicio.strftime('%H:%M')}. "
        f"A nombre de {nombre}."
    )
    numero = re.sub(r"\D", "", barbero["whatsapp"] or "") or re.sub(r"\D", "", WHATSAPP_NUMBER)
    wa_url = f"https://wa.me/{numero}?text={quote(mensaje)}" if numero else None
    return jsonify(ok=True, id=fila["id"], wa_url=wa_url, barbero=barbero["nombre"])


@app.get("/health")
def health():
    # Sirve para el monitor gratuito que mantiene despiertos a Render y Supabase
    with get_conn() as conn:
        conn.execute("select 1")
    return "ok"


if __name__ == "__main__":
    app.run(debug=True)