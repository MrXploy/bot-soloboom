import csv
import os
import time
from flask import Flask, request
import requests

app = Flask(__name__)

# Limpia espacios o comillas accidentales al pegar la clave en Render
API_KEY = os.environ.get("RIOT_API_KEY", "").strip().strip('"').strip("'")

PARTICIPANTES_PUUID = {}
ALIAS_A_PUUID = {}
CAMPEONES = {}
CACHE_ELO = {}  # {puuid: (texto_elo, timestamp)}
TIEMPO_CACHE_SEGUNDOS = 900  # 15 minutos

ABREV_TIER = {
    "IRON": "Hierro",
    "BRONZE": "Bronce",
    "SILVER": "Plata",
    "GOLD": "Oro",
    "PLATINUM": "Platino",
    "EMERALD": "Esmeralda",
    "DIAMOND": "Diamante",
    "MASTER": "Master",
    "GRANDMASTER": "GM",
    "CHALLENGER": "Chall",
}

def cargar_campeones():
    try:
        versiones = requests.get("https://ddragon.leagueoflegends.com/api/versions.json", timeout=5).json()
        ultima_version = versiones[0]
        url_champs = f"https://ddragon.leagueoflegends.com/cdn/{ultima_version}/data/es_MX/champion.json"
        data = requests.get(url_champs, timeout=5).json().get("data", {})
        for info in data.values():
            champ_id = int(info["key"])
            CAMPEONES[champ_id] = info["name"]
    except Exception:
        pass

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

def obtener_elo_soloq(puuid, plataforma):
    ahora = time.time()
    if puuid in CACHE_ELO:
        elo_guardado, ts = CACHE_ELO[puuid]
        if ahora - ts < TIEMPO_CACHE_SEGUNDOS:
            return elo_guardado

    url = f"https://{plataforma}.api.riotgames.com/lol/league/v4/entries/by-puuid/{puuid}"
    headers = {"X-Riot-Token": API_KEY}
    elo_texto = "Unranked"

    try:
        res = requests.get(url, headers=headers, timeout=4)
        if res.status_code == 200:
            for entrada in res.json():
                if entrada.get("queueType") == "RANKED_SOLO_5x5":
                    tier_raw = entrada.get("tier", "").upper()
                    tier = ABREV_TIER.get(tier_raw, tier_raw.capitalize())
                    rank = entrada.get("rank", "")
                    lp = entrada.get("leaguePoints", 0)

                    if tier_raw in ("MASTER", "GRANDMASTER", "CHALLENGER"):
                        elo_texto = f"{tier} {lp} LP"
                    else:
                        elo_texto = f"{tier} {rank} {lp} LP"
                    break
            CACHE_ELO[puuid] = (elo_texto, ahora)
    except Exception:
        pass

    return elo_texto

cargar_campeones()
cargar_participantes()

@app.route("/")
def home():
    estado_key = f"SÍ ({len(API_KEY)} chars)" if API_KEY else "NO (Falta configurar RIOT_API_KEY)"
    return f"Bot SoloBoom activo. {len(PARTICIPANTES_PUUID)} cuentas y {len(CAMPEONES)} campeones cargados. | Cache Elo: {len(CACHE_ELO)} | API Key: {estado_key}"

@app.route("/check")
def check_partida():
    if not API_KEY:
        return "⚠️ Falta configurar RIOT_API_KEY en Render."

    raw_query = request.args.get("player", "").strip()
    if not raw_query:
        raw_query = request.args.get("channel", "").strip()
    query = raw_query.lower()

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
        elo_off = obtener_elo_soloq(puuid_objetivo, plataforma)
        return f"⚪ @{streamer_objetivo} ({riot_id_objetivo} | {elo_off}) NO está en partida ahora."
    elif res.status_code in (401, 403):
        return f"⚠️ API Key vencida o inválida (Error {res.status_code} | Largo key: {len(API_KEY)})."
    elif res.status_code != 200:
        return f"⚠️ No se pudo verificar a @{streamer_objetivo} (Error {res.status_code})."

    data = res.json()
    duracion_min = int(data.get("gameLength", 0) // 60)
    participantes_sala = data.get("participants", [])

    jugador_principal = next((p for p in participantes_sala if p.get("puuid") == puuid_objetivo), None)
    equipo_streamer = jugador_principal.get("teamId") if jugador_principal else None
    champ_principal_id = jugador_principal.get("championId") if jugador_principal else None
    champ_principal = CAMPEONES.get(champ_principal_id, "Campeón desconocido")
    elo_principal = obtener_elo_soloq(puuid_objetivo, plataforma)

    aliados_sb6, enemigos_sb6 = [], []

    for p in participantes_sala:
        p_puuid = p.get("puuid")
        if p_puuid != puuid_objetivo and p_puuid in PARTICIPANTES_PUUID:
            datos_otro = PARTICIPANTES_PUUID[p_puuid]
            nombre_champ = CAMPEONES.get(p.get("championId"), "?")
            elo_otro = obtener_elo_soloq(p_puuid, datos_otro["plataforma"])
            etiqueta = f"@{datos_otro['streamer']} [{nombre_champ} - {elo_otro}]"
            if p.get("teamId") == equipo_streamer:
                aliados_sb6.append(etiqueta)
            else:
                enemigos_sb6.append(etiqueta)

    respuesta = f"🟢 @{streamer_objetivo} ({riot_id_objetivo} | {elo_principal}) jugando {champ_principal} ({duracion_min} min)."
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