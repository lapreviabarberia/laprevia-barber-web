import os
from datetime import datetime, timedelta
from urllib.parse import quote
from zoneinfo import ZoneInfo

import psycopg
from dotenv import load_dotenv
from flask import Flask, jsonify, render_template, request

load_dotenv()

app = Flask(__name__)
BA_TZ = ZoneInfo("America/Argentina/Buenos_Aires")


def get_conn():
    db_url = os.environ.get("DATABASE_URL")
    if not db_url:
        raise RuntimeError("Falta DATABASE_URL")
    return psycopg.connect(db_url)


@app.route("/")
def index():
    with get_conn() as conn, conn.cursor() as cur:
        cur.execute(
            "SELECT id, nombre, duracion_min, precio FROM public.servicios WHERE activo = true ORDER BY id"
        )
        servicios = cur.fetchall()
    return render_template("index.html", servicios=servicios)


@app.route("/api/turnos", methods=["POST"])
def crear_turno():
    data = request.get_json(force=True)
    servicio_id = int(data["servicio_id"])
    nombre = data["cliente_nombre"].strip()
    telefono = data["cliente_telefono"].strip()
    fecha_hora = data["fecha_hora"].strip()  # formato: YYYY-MM-DDTHH:MM

    inicio_local = datetime.strptime(fecha_hora, "%Y-%m-%dT%H:%M").replace(tzinfo=BA_TZ)

    with get_conn() as conn, conn.cursor() as cur:
        cur.execute(
            "SELECT nombre, duracion_min, precio FROM public.servicios WHERE id = %s AND activo = true",
            (servicio_id,),
        )
        srv = cur.fetchone()
        if not srv:
            return jsonify({"error": "Servicio no encontrado"}), 400

        srv_nombre, duracion_min, precio = srv
        fin_local = inicio_local + timedelta(minutes=duracion_min)

        try:
            cur.execute(
                """
                INSERT INTO public.turnos
                  (servicio_id, cliente_nombre, cliente_telefono, inicio, fin, estado)
                VALUES (%s, %s, %s, %s, %s, 'confirmado')
                RETURNING id
                """,
                (servicio_id, nombre, telefono, inicio_local, fin_local),
            )
            turno_id = cur.fetchone()[0]
            conn.commit()
        except psycopg.Error:
            conn.rollback()
            return jsonify({"error": "Ese horario ya está ocupado o se superpone."}), 409

    wa_num = os.environ.get("WHATSAPP_NUMBER", "").strip()
    texto = (
        f"Hola Lucho, soy {nombre}. Reservé turno #{turno_id} en La Previa Barber: "
        f"{srv_nombre} ({duracion_min} min, ${precio}) el {inicio_local.strftime('%d/%m %H:%M')}."
    )
    wa_url = f"https://wa.me/{wa_num}?text={quote(texto)}" if wa_num else ""
    return jsonify({"ok": True, "turno_id": turno_id, "wa_url": wa_url})


if __name__ == "__main__":
    app.run(debug=True)