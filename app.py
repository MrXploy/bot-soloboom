import csv
import os
from flask import Flask, request
import requests

app = Flask(__name__)

# .strip() y .strip('"') limpian espacios o comillas accidentales al pegar en Render
API_KEY = os.environ.get("RIOT_API_KEY", "").strip().strip('"').strip("'")

PARTICIPANTES_PUUID = {}
ALIAS_A_PUUID = {}

def cargar_participantes():
    ruta = os.path.join(os.path.dirname(os.path.abspath(__file__)), "estado_en_vivo_sb6.csv")
    with open(ruta, mode="r", encoding="utf-8-sig") as f:
        for fila in csv.DictReader(f):
            puuid = fila.get("PUUID", "").strip()
            riot_id = fila.get("Riot ID", "").strip()
            streamer = fila.get("Streamer", "").strip()
            aurea = fila.get("Usuario Aurea", "").strip()
            plataforma = fila.get("Plataforma", "la2").strip().lower() or "la2"

            if not puuid:
                continue

            PARTICIPANTES_PUUID[puuid] = {
                "riot_id": riot_id,
                "streamer": streamer or aurea,
                "aurea": aurea,
                "plataforma": plataforma
            }

            posibles_nombres = [
                riot_id.lower(),
                riot_id.split("#")[0].lower(),
                streamer.lower(),
                f"@{streamer.lower()}",
                aurea.lower(),
                f"@{aurea.lower()}"
            ]
            for alias in posibles_nombres:
                if alias and alias != "@":
                    ALIAS_A_PUUID[alias] = puuid

cargar_participantes()

@app.route("/")
def home():
    estado_key = f"SÍ ({len(API_KEY)} chars)" if API_KEY else "NO (Falta configurar RIOT_API_KEY)"
    return f"Bot SoloBoom activo. {len(PARTICIPANTES_PUUID)} cuentas cargadas. | API Key: {estado_key}"

@app.route("/check")
def check_partida():
    if not API_KEY:
        return "⚠️ Falta configurar RIOT_API_KEY en Render."

    query = request.args.get("player", "").strip().lower()
    if not query:
        return "Uso: escribe el <@Streamer o RiotID> después del comando."

    puuid_objetivo = ALIAS_A_PUUID.get(query) or ALIAS_A_PUUID.get(query.lstrip("@"))
    if not puuid_objetivo:
        return f"❌ '{query}' no figura en la lista de participantes #SB6."

    info = PARTICIPANTES_PUUID[puuid_objetivo]
    riot_id_objetivo = info["riot_id"]
    streamer_objetivo = info["streamer"]
    plataforma = info["plataforma"]

    url = f"https://{plataforma}.api.riotgames.com/lol/spectator/v5/active-games/by-summoner/{puuid_objetivo}"
    headers = {"X-Riot-Token": API_KEY}

    try:
        res = requests.get(url, headers=headers, timeout=5)
    except Exception:
        return "⚠️ Error conectando con los servidores de Riot."

    if res.status_code == 404:
        return f"⚪ @{streamer_objetivo} ({riot_id_objetivo}) NO está en partida ahora."
    elif res.status_code in (401, 403):
        return f"⚠️ API Key vencida o inválida (Error {res.status_code} | Largo key: {len(API_KEY)})."
    elif res.status_code != 200:
        return f"⚠️ No se pudo verificar a @{streamer_objetivo} (Error {res.status_code})."

    data = res.json()
    duracion_min = int(data.get("gameLength", 0) // 60)
    participantes_sala = data.get("participants", [])

    equipo_streamer = next((p.get("teamId") for p in participantes_sala if p.get("puuid") == puuid_objetivo), None)
    aliados_sb6, enemigos_sb6 = [], []

    for p in participantes_sala:
        p_puuid = p.get("puuid")
        if p_puuid != puuid_objetivo and p_puuid in PARTICIPANTES_PUUID:
            datos_otro = PARTICIPANTES_PUUID[p_puuid]
            etiqueta = f"@{datos_otro['streamer']} ({datos_otro['riot_id']})"
            if p.get("teamId") == equipo_streamer:
                aliados_sb6.append(etiqueta)
            else:
                enemigos_sb6.append(etiqueta)

    respuesta = f"🟢 @{streamer_objetivo} ({riot_id_objetivo}) en partida ({duracion_min} min)."
    if not aliados_sb6 and not enemigos_sb6:
        respuesta += " Sin otros participantes #SB6 en la sala."
    else:
        partes = []
        if aliados_sb6:
            partes.append(f"Aliados: {', '.join(aliados_sb6)}")
        if enemigos_sb6:
            partes.append(f"En contra: {', '.join(enemigos_sb6)}")
        respuesta += " | " + " // ".join(partes)

    return respuesta

if __name__ == "__main__":
    port = int(os.environ.get("PORT", 5000))
    app.run(host="0.0.0.0", port=port)