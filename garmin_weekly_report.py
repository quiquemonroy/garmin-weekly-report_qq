import datetime
import html
import json
import os
import re
import smtplib
from email.mime.multipart import MIMEMultipart
from email.mime.text import MIMEText

from dotenv import load_dotenv
from garminconnect import Garmin
from google import genai

load_dotenv()


def init_garmin() -> Garmin:
    token_dir = os.path.expanduser(os.getenv("GARMIN_TOKENS", "~/.garminconnect"))
    email = os.getenv("GARMIN_EMAIL")
    password = os.getenv("GARMIN_PASSWORD")

    client = Garmin(email=email, password=password)
    client.login(token_dir)
    return client


def fetch_upcoming_workouts(
    client: Garmin, start_date: datetime.date, end_date: datetime.date
) -> list[dict]:
    details_by_workout_id = {}
    details_by_schedule_id = {}

    try:
        scheduled = client.get_scheduled_workouts_by_period(
            start_date.isoformat(), end_date.isoformat()
        )
        for entry in scheduled or []:
            workout = entry.get("workout") or {}
            wid = workout.get("workoutId")
            sid = entry.get("workoutScheduleId")
            if wid is not None:
                details_by_workout_id[wid] = workout
            if sid is not None:
                details_by_schedule_id[sid] = workout
    except Exception:
        pass

    calendar_items = []
    seen = set()
    dates_to_query = [start_date.isoformat()]
    if end_date.isocalendar()[:2] != start_date.isocalendar()[:2]:
        dates_to_query.append(end_date.isoformat())

    for cdate in dates_to_query:
        try:
            week = client.get_calendar_week(cdate)
            for item in (week or {}).get("calendarItems", []):
                if item.get("itemType") != "workout":
                    continue
                item_date = item.get("date")
                if not item_date:
                    continue
                if not (start_date.isoformat() <= item_date <= end_date.isoformat()):
                    continue
                key = (item_date, item.get("id"), item.get("workoutId"))
                if key in seen:
                    continue
                seen.add(key)
                calendar_items.append(item)
        except Exception:
            pass

    upcoming = []
    for item in sorted(calendar_items, key=lambda x: x.get("date", "")):
        wid = item.get("workoutId")
        sid = item.get("id")
        workout = (
            details_by_workout_id.get(wid)
            or details_by_schedule_id.get(sid)
            or {}
        )

        if not workout and wid is not None:
            try:
                workout = client.get_workout_by_id(wid) or {}
            except Exception:
                workout = {}

        raw_desc = workout.get("description") or ""
        clean_desc = re.sub(r"\s+", " ", html.unescape(raw_desc)).strip() or None

        est_sec = workout.get("estimatedDurationInSecs")
        est_m = workout.get("estimatedDistanceInMeters")
        sport = (
            (workout.get("sportType") or {}).get("sportTypeKey")
            or item.get("sportTypeKey")
        )

        upcoming.append(
            {
                "fecha": item.get("date"),
                "nombre": workout.get("workoutName") or item.get("title"),
                "tipo": sport,
                "descripcion": clean_desc,
                "duracion_estimada_min": round(est_sec / 60, 1) if est_sec else None,
                "distancia_estimada_km": round(est_m / 1000, 2) if est_m else None,
            }
        )

    return upcoming


def fetch_weekly_data(client: Garmin) -> dict:
    today = datetime.date.today()
    start_date = today - datetime.timedelta(days=7)
    end_date = today - datetime.timedelta(days=1)
    next_start = today
    next_end = today + datetime.timedelta(days=6)

    raw_activities = client.get_activities_by_date(
        start_date.isoformat(), end_date.isoformat()
    )

    activities = []
    for act in raw_activities:
        activities.append(
            {
                "fecha": act.get("startTimeLocal"),
                "nombre": act.get("activityName"),
                "tipo": act.get("activityType", {}).get("typeKey"),
                "distancia_km": round((act.get("distance") or 0) / 1000, 2),
                "duracion_min": round((act.get("duration") or 0) / 60, 1),
                "desnivel_positivo_m": act.get("elevationGain"),
                "fc_media": act.get("averageHR"),
                "fc_max": act.get("maxHR"),
                "efecto_aerobico": act.get("aerobicTrainingEffect"),
                "efecto_anaerobico": act.get("anaerobicTrainingEffect"),
                "carga_entrenamiento": act.get("activityTrainingLoad"),
            }
        )

    daily_metrics = []
    for i in range(7):
        day = (start_date + datetime.timedelta(days=i)).isoformat()
        day_data = {"fecha": day}

        try:
            stats = client.get_stats(day)
            day_data["fc_reposo"] = stats.get("restingHeartRate")
            day_data["estres_medio"] = stats.get("averageStressLevel")
            day_data["body_battery_max"] = stats.get("bodyBatteryHighestValue")
            day_data["body_battery_min"] = stats.get("bodyBatteryLowestValue")
            day_data["pasos"] = stats.get("totalSteps")
        except Exception:
            pass

        try:
            sleep = client.get_sleep_data(day)
            dto = sleep.get("dailySleepDTO", {})
            sleep_sec = dto.get("sleepTimeSeconds")
            day_data["sueno_horas"] = round(sleep_sec / 3600, 2) if sleep_sec else None
            day_data["puntuacion_sueno"] = (
                dto.get("sleepScores", {}).get("overall", {}).get("value")
            )
        except Exception:
            pass

        try:
            hrv = client.get_hrv_data(day)
            if hrv and "hrvSummary" in hrv:
                day_data["hrv_media_nocturna"] = hrv["hrvSummary"].get("lastNightAvg")
                day_data["hrv_estado"] = hrv["hrvSummary"].get("status")
        except Exception:
            pass

        try:
            readiness = client.get_training_readiness(day)
            if isinstance(readiness, list) and readiness:
                day_data["predisposicion_entrenamiento"] = readiness[0].get("score")
        except Exception:
            pass

        daily_metrics.append(day_data)

    upcoming_workouts = fetch_upcoming_workouts(client, next_start, next_end)

    return {
        "periodo_analizado": f"{start_date.isoformat()} a {end_date.isoformat()}",
        "periodo_entrante": f"{next_start.isoformat()} a {next_end.isoformat()}",
        "actividades": activities,
        "metricas_diarias": daily_metrics,
        "entrenamientos_semana_entrante": upcoming_workouts,
    }


def analyze_data(data: dict) -> str:
    client = genai.Client(api_key=os.getenv("GEMINI_API_KEY"))

    prompt = f"""
Actúa como una persona cercana con experiencia en deportes de resistencia que resume la semana de entrenamiento de manera natural, como lo haría alguien de confianza con quien sales a entrenar.
Analiza estos datos de Garmin de los últimos 7 días junto con los entrenamientos planificados para la semana entrante:

{json.dumps(data, ensure_ascii=False, indent=2)}

Escribe el resumen en HTML limpio (sin etiquetas <html>, <head> ni <body>, solo el contenido interno con estilos inline sencillos y agradables de leer en el correo).
Organízalo en 5 bloques claros:
1. Resumen de la semana: cuánto te has movido en total (km, tiempo, desnivel positivo), cuántas salidas han caído y qué actividades has hecho.
2. Esfuerzo y sensaciones: qué cuentan el pulso y la carga de entrenamiento sobre la caña que te has metido, explicado de forma llana y sin jerga de laboratorio.
3. Descanso y recuperación: cómo han ido el sueño, el estrés, el pulso en reposo, la VFC y la Body Battery. Traduce los números a algo práctico: si el cuerpo está asimilando bien el trabajo o si empieza a pedir un respiro.
4. Lo que te toca esta semana ({data['periodo_entrante']}): repaso día a día de los entrenamientos programados (incluyendo descansos, tipo de sesión, duración o distancia estimada y lo que pide cada descripción).
5. Cómo encarar la semana: de 3 a 5 consejos concretos y realistas cruzando tu estado de recuperación actual con las sesiones que tienes por delante (en qué días conviene regular, dónde poner foco en el pulso o el descanso, etc.).

Reglas:
- Tono coloquial, cercano, natural y directo. Evita tecnicismos innecesarios y, si mencionas alguna métrica de Garmin, explícala de forma sencilla.
- Nada de tono condescendiente, frases motivacionales vacías ni relleno.
- Usa lenguaje inclusivo.
- Si falta algún dato o no hay entrenamientos planificados para algún día, dilo claramente sin inventar nada.
- Devuelve únicamente el código HTML sin bloques de código Markdown.
"""

    response = client.models.generate_content(
        model="gemini-3.5-flash-lite",
        contents=prompt,
    )

    report_html = response.text.strip()
    report_html = re.sub(r"^```html\s*|\s*```$", "", report_html, flags=re.IGNORECASE)
    return report_html


def send_email(subject: str, html_body: str) -> None:
    smtp_server = os.getenv("SMTP_SERVER", "smtp.gmail.com")
    smtp_port = int(os.getenv("SMTP_PORT", "465"))
    user = os.getenv("EMAIL_USER")
    password = os.getenv("EMAIL_PASS")
    recipient = os.getenv("EMAIL_TO")

    msg = MIMEMultipart("alternative")
    msg["Subject"] = subject
    msg["From"] = user
    msg["To"] = recipient
    msg.attach(MIMEText(html_body, "html", "utf-8"))

    with smtplib.SMTP_SSL(smtp_server, smtp_port) as server:
        server.login(user, password)
        server.sendmail(user, recipient, msg.as_string())


def main() -> None:
    garmin = init_garmin()
    weekly_data = fetch_weekly_data(garmin)
    report_html = analyze_data(weekly_data)

    subject = f"Resumen semanal Garmin ({weekly_data['periodo_analizado']})"
    send_email(subject, report_html)
    print(f"Informe enviado correctamente a {os.getenv('EMAIL_TO')}.")


if __name__ == "__main__":
    main()
