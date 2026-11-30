import csv
import os
from flask import Flask, request
import requests

app = Flask(__name__)

API_KEY = os.environ.get("RIOT_API_KEY", "")
PLATAFORMA = "la2"  # LAS

PARTICIPANTES_PUUID = {}
NOMBRE_A_PUUID = {}

def cargar_participantes():
    ruta = os.path.join(os.path.dirname(os.path.abspath(__file__)), "estado_en_vivo_sb6.csv")
    with open(ruta, mode="r", encoding="utf-8-sig") as f:
        for fila in csv.DictReader(f):
            puuid = fila.get("PUUID", "").strip()
            riot_id = fila.get("Riot ID", "").strip()
            aurea = fila.get("Usuario Aurea", "").strip()
            if puuid and riot_id:
                PARTICIPANTES_PUUID[puuid] = {"riot_id": riot_id, "aurea": aurea}
                NOMBRE_A_PUUID[riot_id.lower()] = puuid
                solo_nombre = riot_id.split("#")[0].lower()
                NOMBRE_A_PUUID[solo_nombre] = puuid

cargar_participantes()

@app.route("/")
def home():
    return "Bot SoloBoom activo."

@app.route("/check")
def check_partida():
    query = request.args.get("player", "").strip().lower()
    if not query:
        return "Uso: !sb6 <Nombre del jugador>"

    puuid_objetivo = NOMBRE_A_PUUID.get(query)
    if not puuid_objetivo:
        return f"❌ '{query}' no figura en la lista de participantes #SB6."

    riot_id_objetivo = PARTICIPANTES_PUUID[puuid_objetivo]["riot_id"]
    url = f"https://{PLATAFORMA}.api.riotgames.com/lol/spectator/v5/active-games/by-summoner/{puuid_objetivo}"
    headers = {"X-Riot-Token": API_KEY}

    try:
        res = requests.get(url, headers=headers, timeout=5)
    except Exception:
        return "⚠️ Error conectando con los servidores de Riot."

    if res.status_code == 404:
        return f"⚪ {riot_id_objetivo} NO está en partida en este momento."
    elif res.status_code != 200:
        return f"⚠️ No se pudo verificar el estado de {riot_id_objetivo} (Error {res.status_code})."

    data = res.json()
    duracion_min = int(data.get("gameLength", 0) // 60)
    participantes_sala = data.get("participants", [])

    equipo_streamer = next((p.get("teamId") for p in participantes_sala if p.get("puuid") == puuid_objetivo), None)
    aliados_sb6, enemigos_sb6 = [], []

    for p in participantes_sala:
        p_puuid = p.get("puuid")
        if p_puuid != puuid_objetivo and p_puuid in PARTICIPANTES_PUUID:
            nombre_encontrado = PARTICIPANTES_PUUID[p_puuid]["riot_id"]
            if p.get("teamId") == equipo_streamer:
                aliados_sb6.append(nombre_encontrado)
            else:
                enemigos_sb6.append(nombre_encontrado)

    respuesta = f"🟢 {riot_id_objetivo} está en partida ({duracion_min} min)."
    if not aliados_sb6 and not enemigos_sb6:
        respuesta += " No comparte sala con otros participantes #SB6."
    else:
        partes = []
        if aliados_sb6:
            partes.append(f"Aliados: {', '.join(aliados_sb6)}")
        if enemigos_sb6:
            partes.append(f"En contra: {', '.join(enemigos_sb6)}")
        respuesta += " | Comparte con -> " + " // ".join(partes)

    return respuesta

if __name__ == "__main__":
    port = int(os.environ.get("PORT", 5000))
    app.run(host="0.0.0.0", port=port)