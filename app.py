import csv
import json
import os
import time
from flask import Flask, request
import requests

app = Flask(__name__)

# Variables de entorno en Render
API_KEY = os.environ.get("RIOT_API_KEY", "").strip().strip('"').strip("'")
UPSTASH_URL = os.environ.get("UPSTASH_REDIS_REST_URL", "").strip().strip('"').strip("'").rstrip("/")
UPSTASH_TOKEN = os.environ.get("UPSTASH_REDIS_REST_TOKEN", "").strip().strip('"').strip("'")

PARTICIPANTES_PUUID = {}
ALIAS_A_PUUID = {}
CAMPEONES = {}

# Cachés en RAM (se mantienen vivas con UptimeRobot)
CACHE_ELO = {}           # {puuid: (texto_elo, timestamp)}
TIEMPO_CACHE_ELO = 900   # 15 minutos

CACHE_PARTIDA = {}           # {puuid: (estado_dict, timestamp)}
TIEMPO_CACHE_PARTIDA = 120   # 2 minutos

# Mapeo de plataforma a región continental para Match-V5
PLATAFORMA_A_REGION = {
    "la1": "americas",
    "la2": "americas",
    "br1": "americas",
    "na1": "americas",
    "euw1": "europe",
    "eun1": "europe",
    "kr": "asia",
    "jp1": "asia",
}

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

# --- FUNCIONES DE UPSTASH REDIS (REST API) ---

def redis_cmd(*args):
    """Ejecuta un comando en Upstash Redis vía HTTP POST."""
    if not UPSTASH_URL or not UPSTASH_TOKEN:
        return None
    try:
        res = requests.post(
            UPSTASH_URL,
            headers={"Authorization": f"Bearer {UPSTASH_TOKEN}"},
            json=list(args),
            timeout=3
        )
        if res.status_code == 200:
            return res.json().get("result")
    except Exception:
        pass
    return None

def obtener_h2h(puuid_yo, puuid_rival):
    """Devuelve (mis_victorias, sus_victorias) entre dos jugadores."""
    if not UPSTASH_URL or not UPSTASH_TOKEN:
        return 0, 0
    p1, p2 = sorted([puuid_yo, puuid_rival])
    raw = redis_cmd("GET", f"sb6:h2h:{p1}:{p2}")
    if not raw:
        return 0, 0
    try:
        datos = json.loads(raw)
        return int(datos.get(puuid_yo, 0)), int(datos.get(puuid_rival, 0))
    except Exception:
        return 0, 0

def registrar_victoria_h2h(puuid_ganador, puuid_perdedor):
    """Suma +1 victoria al ganador en el historial contra el perdedor e indexa la rivalidad."""
    p1, p2 = sorted([puuid_ganador, puuid_perdedor])
    clave = f"sb6:h2h:{p1}:{p2}"
    raw = redis_cmd("GET", clave)
    datos = {p1: 0, p2: 0}
    if raw:
        try:
            datos = json.loads(raw)
        except Exception:
            pass
    datos[puuid_ganador] = int(datos.get(puuid_ganador, 0)) + 1
    redis_cmd("SET", clave, json.dumps(datos))

    # Indexar rivalidad en ambos jugadores para consultas rápidas de !historial
    redis_cmd("SADD", f"sb6:rivales:{puuid_ganador}", puuid_perdedor)
    redis_cmd("SADD", f"sb6:rivales:{puuid_perdedor}", puuid_ganador)

def guardar_pendiente_si_hay_rivales(match_id, plataforma, jugadores_sb6):
    """Si hay participantes en equipos opuestos, guarda el match_id como pendiente."""
    if not UPSTASH_URL or not UPSTASH_TOKEN or len(jugadores_sb6) < 2:
        return

    equipos = set(j["team_id"] for j in jugadores_sb6)
    if len(equipos) < 2:
        return  # Todos están en el mismo equipo, no hay cruce en contra

    # Evitar reescribir si ya fue procesada o ya está registrada
    ya_procesada = redis_cmd("GET", f"sb6:proc:{match_id}")
    if ya_procesada:
        return

    payload = json.dumps({
        "match_id": match_id,
        "plataforma": plataforma,
        "puuids": [j["puuid"] for j in jugadores_sb6]
    })

    for j in jugadores_sb6:
        # Expira en 12 horas  si nunca se vuelve a consultar
        redis_cmd("SET", f"sb6:pend:{j['puuid']}", payload, "EX", 43200)

def resolver_pendiente_jugador(puuid_jugador, match_id_actual=None):
    """Revisa si el jugador tenía una partida pendiente con rivales SB6 y procesa el ganador."""
    if not UPSTASH_URL or not UPSTASH_TOKEN:
        return

    clave_pend = f"sb6:pend:{puuid_jugador}"
    raw = redis_cmd("GET", clave_pend)
    if not raw:
        return

    try:
        pend = json.loads(raw)
    except Exception:
        redis_cmd("DEL", clave_pend)
        return

    match_id = pend.get("match_id")
    # Si sigue jugando exactamente esa misma partida en vivo, todavía no terminó
    if match_id_actual and match_id == match_id_actual:
        return

    # Verificar si otro jugador de esa sala ya procesó este match_id
    if redis_cmd("GET", f"sb6:proc:{match_id}"):
        redis_cmd("DEL", clave_pend)
        return

    plataforma = pend.get("plataforma", "la2")
    region = PLATAFORMA_A_REGION.get(plataforma, "americas")
    url = f"https://{region}.api.riotgames.com/lol/match/v5/matches/{match_id}"
    headers = {"X-Riot-Token": API_KEY}

    try:
        res = requests.get(url, headers=headers, timeout=5)
        if res.status_code == 200:
            info_match = res.json().get("info", {})
            participantes = info_match.get("participants", [])

            ganadores_sb6 = []
            perdedores_sb6 = []

            for p in participantes:
                p_puuid = p.get("puuid")
                if p_puuid in PARTICIPANTES_PUUID:
                    if p.get("win") is True:
                        ganadores_sb6.append(p_puuid)
                    elif p.get("win") is False:
                        perdedores_sb6.append(p_puuid)

            # Registrar cada cruce 1v1 entre ganadores y perdedores del torneo en esa partida
            if ganadores_sb6 and perdedores_sb6:
                for g in ganadores_sb6:
                    for per in perdedores_sb6:
                        registrar_victoria_h2h(g, per)

            # Marcar match como procesado por 7 días y limpiar pendiente
            redis_cmd("SET", f"sb6:proc:{match_id}", "1", "EX", 604800)
            redis_cmd("DEL", clave_pend)

        elif res.status_code == 404:
            # Si pasó mucho tiempo o fue remake sin registro, limpiar pendiente si tiene >2h
            pass
    except Exception:
        pass

# --- CARGA INICIAL ---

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
        if ahora - ts < TIEMPO_CACHE_ELO:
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

def formatear_respuesta_partida(estado, ahora, ts_guardado):
    if not estado["en_partida"]:
        return f"⚪ @{estado['streamer']} ({estado['riot_id']} | {estado['elo_principal']}) NO está en partida ahora."

    segundos_totales = estado["game_length"] + int(ahora - ts_guardado)
    duracion_min = max(0, segundos_totales // 60)

    respuesta = f"🟢 @{estado['streamer']} ({estado['riot_id']} | {estado['elo_principal']}) jugando {estado['champ_principal']} ({duracion_min} min)."
    if not estado["aliados"] and not estado["enemigos"]:
        respuesta += " Sin otros participantes #SB6 en la sala."
    else:
        partes = []
        if estado["aliados"]:
            partes.append(f"Aliados: {', '.join(estado['aliados'])}")
        if estado["enemigos"]:
            partes.append(f"En contra: {', '.join(estado['enemigos'])}")
        respuesta += " | " + " // ".join(partes)

    return respuesta

cargar_campeones()
cargar_participantes()

@app.route("/")
def home():
    estado_key = f"SÍ ({len(API_KEY)} chars)" if API_KEY else "NO"
    estado_redis = "Conectado" if (UPSTASH_URL and UPSTASH_TOKEN) else "Sin configurar"
    return (
        f"Bot SoloBoom activo. {len(PARTICIPANTES_PUUID)} cuentas y {len(CAMPEONES)} campeones cargados. | "
        f"Cache Partidas (2m): {len(CACHE_PARTIDA)} | Cache Elo (15m): {len(CACHE_ELO)} | "
        f"Upstash H2H: {estado_redis} | API Key: {estado_key}"
    )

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

    ahora = time.time()

    # 1. Revisar si la partida en vivo está en caché RAM (2 minutos)
    if puuid_objetivo in CACHE_PARTIDA:
        estado_guardado, ts_partida = CACHE_PARTIDA[puuid_objetivo]
        if ahora - ts_partida < TIEMPO_CACHE_PARTIDA:
            return formatear_respuesta_partida(estado_guardado, ahora, ts_partida)

    # 2. Consultar Spectator-V5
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
        # Como ya no está en partida, resolvemos si tenía un cruce pendiente de registrar
        resolver_pendiente_jugador(puuid_objetivo, match_id_actual=None)

        elo_off = obtener_elo_soloq(puuid_objetivo, plataforma)
        estado = {
            "en_partida": False,
            "streamer": streamer_objetivo,
            "riot_id": riot_id_objetivo,
            "elo_principal": elo_off
        }
        CACHE_PARTIDA[puuid_objetivo] = (estado, ahora)
        return formatear_respuesta_partida(estado, ahora, ahora)

    elif res.status_code == 429:
        return "⏳ Muchos pedidos juntos en el torneo, intenta de nuevo en unos segundos."
    elif res.status_code in (401, 403):
        return f"⚠️ API Key vencida o inválida (Error {res.status_code} | Largo key: {len(API_KEY)})."
    elif res.status_code != 200:
        return f"⚠️ No se pudo verificar a @{streamer_objetivo} (Error {res.status_code})."

    data = res.json()
    game_id = data.get("gameId")
    platform_id = data.get("platformId", plataforma.upper())
    match_id_actual = f"{platform_id}_{game_id}" if game_id else None
    game_length = int(data.get("gameLength", 0))
    participantes_sala = data.get("participants", [])

    # 3. Recolectar participantes de #SB6 en la sala y resolver pendientes anteriores si cambiaron de partida
    jugadores_sb6_en_sala = []
    for p in participantes_sala:
        p_puuid = p.get("puuid")
        if p_puuid in PARTICIPANTES_PUUID:
            resolver_pendiente_jugador(p_puuid, match_id_actual=match_id_actual)
            datos_p = PARTICIPANTES_PUUID[p_puuid]
            nombre_champ = CAMPEONES.get(p.get("championId"), "Campeón desconocido")
            elo_p = obtener_elo_soloq(p_puuid, datos_p["plataforma"])
            jugadores_sb6_en_sala.append({
                "puuid": p_puuid,
                "team_id": p.get("teamId"),
                "streamer": datos_p["streamer"],
                "riot_id": datos_p["riot_id"],
                "champ": nombre_champ,
                "elo": elo_p
            })

    # 4. Si hay rivales de #SB6 en contra, guardar esta partida como pendiente para sumar el resultado al terminar
    if match_id_actual:
        guardar_pendiente_si_hay_rivales(match_id_actual, plataforma, jugadores_sb6_en_sala)

    # 5. Pre-llenar el caché de partida para TODOS los participantes de #SB6 en la sala (incluyendo historial H2H contra rivales)
    for jugador in jugadores_sb6_en_sala:
        aliados = [
            f"@{otro['streamer']} [{otro['champ']} - {otro['elo']}]"
            for otro in jugadores_sb6_en_sala
            if otro["puuid"] != jugador["puuid"] and otro["team_id"] == jugador["team_id"]
        ]

        enemigos = []
        for otro in jugadores_sb6_en_sala:
            if otro["puuid"] != jugador["puuid"] and otro["team_id"] != jugador["team_id"]:
                wins_yo, wins_rival = obtener_h2h(jugador["puuid"], otro["puuid"])
                texto_h2h = f" | Historial: {wins_yo}-{wins_rival}" if (wins_yo > 0 or wins_rival > 0) else ""
                enemigos.append(f"@{otro['streamer']} [{otro['champ']} - {otro['elo']}{texto_h2h}]")

        estado_jugador = {
            "en_partida": True,
            "streamer": jugador["streamer"],
            "riot_id": jugador["riot_id"],
            "elo_principal": jugador["elo"],
            "champ_principal": jugador["champ"],
            "game_length": game_length,
            "aliados": aliados,
            "enemigos": enemigos
        }
        CACHE_PARTIDA[jugador["puuid"]] = (estado_jugador, ahora)

    estado_objetivo, ts_obj = CACHE_PARTIDA[puuid_objetivo]
    return formatear_respuesta_partida(estado_objetivo, ahora, ts_obj)

@app.route("/versus")
def check_versus():
    p1_raw = request.args.get("p1", "").strip()
    p2_raw = request.args.get("p2", "").strip()

    # Si mandan ambos juntos en un solo parámetro (ej: ?q=enga10 1frqn o ?q=enga10 vs 1frqn)
    if not p2_raw and p1_raw:
        partes = [x for x in p1_raw.replace(" vs ", " ").replace(" VS ", " ").split() if x]
        if len(partes) >= 2:
            p1_raw, p2_raw = partes[0], partes[1]

    # Si solo pusieron un rival en el chat, comparamos al dueño del canal contra ese rival
    if not p2_raw and p1_raw:
        canal = request.args.get("channel", "").strip()
        if canal and canal.lower() != p1_raw.lower():
            p2_raw = p1_raw
            p1_raw = canal

    if not p1_raw or not p2_raw:
        return "Uso: !versus <@Jugador1> <@Jugador2> (o !versus <@Rival> para comparar con el streamer)."

    puuid1 = ALIAS_A_PUUID.get(p1_raw.lower()) or ALIAS_A_PUUID.get(p1_raw.lower().lstrip("@"))
    puuid2 = ALIAS_A_PUUID.get(p2_raw.lower()) or ALIAS_A_PUUID.get(p2_raw.lower().lstrip("@"))

    if not puuid1:
        return f"❌ '{p1_raw}' no figura en la lista de participantes #SB6."
    if not puuid2:
        return f"❌ '{p2_raw}' no figura en la lista de participantes #SB6."
    if puuid1 == puuid2:
        return "⚠️ Tenés que poner dos participantes distintos para comparar el historial."

    info1 = PARTICIPANTES_PUUID[puuid1]
    info2 = PARTICIPANTES_PUUID[puuid2]
    wins1, wins2 = obtener_h2h(puuid1, puuid2)

    if wins1 == 0 and wins2 == 0:
        return f"⚔️ @{info1['streamer']} vs @{info2['streamer']}: Todavía no registran enfrentamientos en contra en #SB6."

    return f"⚔️ Historial #SB6: @{info1['streamer']} ({wins1}) - ({wins2}) @{info2['streamer']}"

@app.route("/historial")
def check_historial():
    if not UPSTASH_URL or not UPSTASH_TOKEN:
        return "⚠️ Upstash no está configurado."

    raw_query = request.args.get("player", "").strip()
    if not raw_query:
        raw_query = request.args.get("channel", "").strip()
    query = raw_query.lower()

    if not query:
        return "Uso: !historial <@Streamer o RiotID>"

    puuid_obj = ALIAS_A_PUUID.get(query) or ALIAS_A_PUUID.get(query.lstrip("@"))
    if not puuid_obj:
        return f"❌ '{raw_query}' no figura en la lista de participantes #SB6."

    info_obj = PARTICIPANTES_PUUID[puuid_obj]
    rivales_puuids = redis_cmd("SMEMBERS", f"sb6:rivales:{puuid_obj}") or []

    # Respaldo automático: si el índice aún no existe, busca claves viejas con SCAN y lo reconstruye
    if not rivales_puuids:
        cursor = "0"
        encontrados = set()
        while True:
            res_scan = redis_cmd("SCAN", cursor, "MATCH", f"sb6:h2h:*{puuid_obj}*", "COUNT", "200")
            if not res_scan or len(res_scan) < 2:
                break
            cursor, claves = res_scan[0], res_scan[1]
            for c in claves:
                partes = c.split(":")
                if len(partes) == 4:
                    otro = partes[3] if partes[2] == puuid_obj else partes[2]
                    if otro != puuid_obj:
                        encontrados.add(otro)
                        redis_cmd("SADD", f"sb6:rivales:{puuid_obj}", otro)
            if cursor == "0":
                break
        rivales_puuids = list(encontrados)

    if not rivales_puuids:
        return f"📜 @{info_obj['streamer']} todavía no registra enfrentamientos en contra en #SB6."

    # Traer todos los marcadores H2H en un solo comando MGET
    claves_h2h = []
    for r_puuid in rivales_puuids:
        p1, p2 = sorted([puuid_obj, r_puuid])
        claves_h2h.append(f"sb6:h2h:{p1}:{p2}")

    resultados_raw = redis_cmd("MGET", *claves_h2h) or []

    lista_rivales = []
    total_wins = 0
    total_losses = 0

    for r_puuid, raw in zip(rivales_puuids, resultados_raw):
        if not raw:
            continue
        try:
            datos = json.loads(raw)
            w = int(datos.get(puuid_obj, 0))
            l = int(datos.get(r_puuid, 0))
            if w == 0 and l == 0:
                continue
            total_wins += w
            total_losses += l
            nombre_rival = PARTICIPANTES_PUUID.get(r_puuid, {}).get("streamer", "Desconocido")
            lista_rivales.append((w + l, w, l, nombre_rival))
        except Exception:
            continue

    if not lista_rivales:
        return f"📜 @{info_obj['streamer']} todavía no registra enfrentamientos en contra en #SB6."

    # Ordenar por mayor cantidad de enfrentamientos jugados (y luego por victorias)
    lista_rivales.sort(key=lambda x: (x[0], x[1]), reverse=True)

    top_n = 8
    top_str = [f"@{nombre} ({w}-{l})" for _, w, l, nombre in lista_rivales[:top_n]]
    extra = len(lista_rivales) - top_n
    sufijo_extra = f" (+{extra} rivales más)" if extra > 0 else ""

    return (
        f"📜 Historial #SB6 de @{info_obj['streamer']} (Global: {total_wins}V - {total_losses}D): "
        f"{', '.join(top_str)}{sufijo_extra}"
    )

@app.route("/test_h2h")
def test_h2h():
    if not UPSTASH_URL or not UPSTASH_TOKEN:
        return "⚠️ Upstash no está configurado."

    ganador_raw = request.args.get("ganador", "").strip()
    perdedor_raw = request.args.get("perdedor", "").strip()

    if not ganador_raw or not perdedor_raw:
        return "Uso: /test_h2h?ganador=Xploy_&perdedor=Minmei_"

    p_gan = ALIAS_A_PUUID.get(ganador_raw.lower()) or ALIAS_A_PUUID.get(ganador_raw.lower().lstrip("@"))
    p_per = ALIAS_A_PUUID.get(perdedor_raw.lower()) or ALIAS_A_PUUID.get(perdedor_raw.lower().lstrip("@"))

    if not p_gan:
        return f"❌ '{ganador_raw}' no figura en el CSV."
    if not p_per:
        return f"❌ '{perdedor_raw}' no figura en el CSV."
    if p_gan == p_per:
        return "⚠️ Tienen que ser dos jugadores distintos."

    registrar_victoria_h2h(p_gan, p_per)
    w_gan, w_per = obtener_h2h(p_gan, p_per)

    n_gan = PARTICIPANTES_PUUID[p_gan]["streamer"]
    n_per = PARTICIPANTES_PUUID[p_per]["streamer"]
    return f"✅ Simulado: +1 victoria para @{n_gan} vs @{n_per}. Marcador actual: {w_gan}-{w_per}"


if __name__ == "__main__":
    port = int(os.environ.get("PORT", 5000))
    app.run(host="0.0.0.0", port=port)
