import datetime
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

    try:
        client = Garmin()
        client.login(token_dir)
    except Exception:
        client = Garmin(email=email, password=password)
        client.login()
        client.garth.dump(token_dir)

    return client


def fetch_weekly_data(client: Garmin) -> dict:
    today = datetime.date.today()
    start_date = today - datetime.timedelta(days=7)
    end_date = today - datetime.timedelta(days=1)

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

    return {
        "periodo": f"{start_date.isoformat()} a {end_date.isoformat()}",
        "actividades": activities,
        "metricas_diarias": daily_metrics,
    }


def analyze_data(data: dict) -> str:
    client = genai.Client(api_key=os.getenv("GEMINI_API_KEY"))

    prompt = f"""
Actúa como especialista en análisis de datos deportivos y entrenamiento de resistencia.
Analiza los siguientes datos de Garmin correspondientes a la última semana:

{json.dumps(data, ensure_ascii=False, indent=2)}

Genera un informe estructurado en HTML limpio (sin etiquetas <html>, <head> ni <body>, solo el contenido interno con estilos inline sencillos para lectura en clientes de correo).
Incluye estas secciones:
1. Resumen cuantitativo: volumen total (km, horas, desnivel positivo), número de sesiones y distribución por tipo de actividad.
2. Carga e intensidad: análisis de frecuencias cardíacas, efecto de entrenamiento y carga acumulada.
3. Recuperación y salud: evolución de la VFC (HRV), frecuencia cardíaca en reposo, sueño, estrés y Body Battery. Señala signos de fatiga acumulada o buena asimilación.
4. Recomendaciones para la próxima semana: 3 a 5 ajustes concretos y accionables (carga, descanso, intensidad o volumen) basados estrictamente en los datos disponibles.

Reglas:
- Si falta algún dato, indícalo sin inventar valores.
- Tono técnico, directo y sin relleno.
- Devuelve únicamente el código HTML sin bloques de código Markdown.
"""

    response = client.models.generate_content(
        model="gemini-2.5-flash",
        contents=prompt,
    )

    html = response.text.strip()
    html = re.sub(r"^```html\s*|\s*```$", "", html, flags=re.IGNORECASE)
    return html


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

    subject = f"Resumen semanal Garmin ({weekly_data['periodo']})"
    send_email(subject, report_html)
    print(f"Informe enviado correctamente a {os.getenv('EMAIL_TO')}.")


if __name__ == "__main__":
    main()
