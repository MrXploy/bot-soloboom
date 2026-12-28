import csv
import json
import os
import time
import requests
from datetime import datetime, timezone, timedelta
from flask import Flask, jsonify, make_response, request

# Horario de Argentina (UTC-3): domingo 20/12/2026 a las 16:00 hs
TZ_ARG = timezone(timedelta(hours=-3))
RECAP_ACTIVACION_TS = datetime(2026, 12, 19, 17, 0, 0, tzinfo=TZ_ARG).timestamp()
RECAP_SUFIJO = " | Mirá tu Recap del Soloboom acá: https://bot-soloboom.pages.dev "

# Cierre del evento: domingo 20/12/2026 a las 17:00 hs ARG
EVENTO_FIN_TS = datetime(2026, 12, 20, 17, 0, 0, tzinfo=TZ_ARG).timestamp()


def formatear_tiempo_restante(ahora):
    restante = int(EVENTO_FIN_TS - ahora)
    if restante <= 0:
        return "Evento finalizado"
    dias = restante // 86400
    horas = (restante % 86400) // 3600
    minutos = (restante % 3600) // 60
    if dias > 0:
        return f"{dias}d{horas}hs Restantes"
    if horas > 0:
        return f"{horas}hs{minutos}m Restantes"
    return f"{minutos}m Restantes"


app = Flask(__name__, static_folder="static", static_url_path="")


# @app.route("/recap")  # Ruta del torneo conservada para restaurarla si hace falta.
def recap_page():
    return app.send_static_file("index.html")


# --- CONFIGURACIÓN Y VARIABLES DE ENTORNO ---
API_KEY = os.environ.get("RIOT_API_KEY", "").strip()
UPSTASH_URL = os.environ.get("UPSTASH_REDIS_REST_URL", "").strip().rstrip("/")
UPSTASH_TOKEN = os.environ.get("UPSTASH_REDIS_REST_TOKEN", "").strip()
ARCHIVO_CSV = "estado_en_vivo_sb6.csv"

PLATAFORMA_A_RUTA = {
    "la1": "americas",
    "la2": "americas",
    "br1": "americas",
    "na1": "americas",
    "euw1": "europe",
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
    "CHALLENGER": "Challenger",
}

ABREV_CORTA = {
    "IRON": "H",
    "BRONZE": "B",
    "SILVER": "P",
    "GOLD": "O",
    "PLATINUM": "Pl",
    "EMERALD": "E",
    "DIAMOND": "D",
    "MASTER": "M",
    "GRANDMASTER": "GM",
    "CHALLENGER": "C",
}

# --- CACHÉS EN MEMORIA ---
PARTICIPANTES_PUUID = {}  # puuid -> dict con datos del jugador
ALIAS_A_PUUID = {}        # streamer / aurea / riot_id (lowercase) -> puuid
CAMPEONES = {}            # championId (int) -> nombre del campeón
CACHE_ELO = {}            # puuid -> (dict_soloq, timestamp)
CACHE_PARTIDA = {}        # puuid -> (dict_estado, timestamp)
CACHE_TTL_SESION = {}     # puuid -> timestamp ultima renovacion de EXPIRE en Redis

TIEMPO_CACHE_ELO = 900       # 15 minutos (ahorra API key)
TIEMPO_CACHE_PARTIDA = 45    # 45 segundos
INACTIVIDAD_SESION = 21600   # 6 horas sin actividad resetean la sesión
INTERVALO_RENOVAR_TTL = 1800 # Renueva EXPIRE en Upstash como máximo cada 30 min


# --- FUNCIONES DE UPSTASH REDIS (REST API) ---
def redis_cmd(*args):
    if not UPSTASH_URL or not UPSTASH_TOKEN:
        return None
    try:
        res = requests.post(
            UPSTASH_URL,
            headers={"Authorization": f"Bearer {UPSTASH_TOKEN}"},
            json=list(args),
            timeout=4,
        )
        if res.status_code == 200:
            return res.json().get("result")
    except Exception:
        pass
    return None


def renovar_ttl_sesion(puuid):
    """Mantiene viva la sesión en Upstash sin gastar llamadas a Riot API ni saturar Redis."""
    if not UPSTASH_URL or not UPSTASH_TOKEN:
        return
    ahora = time.time()
    if ahora - CACHE_TTL_SESION.get(puuid, 0) < INTERVALO_RENOVAR_TTL:
        return
    redis_cmd("EXPIRE", f"sb6:sesion:{puuid}", str(INACTIVIDAD_SESION))
    CACHE_TTL_SESION[puuid] = ahora


def obtener_h2h(puuid1, puuid2):
    """Devuelve (victorias_puuid1, victorias_puuid2) desde Upstash."""
    p1, p2 = sorted([puuid1, puuid2])
    raw = redis_cmd("GET", f"sb6:h2h:{p1}:{p2}")
    if not raw:
        return 0, 0
    try:
        datos = json.loads(raw)
        return int(datos.get(puuid1, 0)), int(datos.get(puuid2, 0))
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

    redis_cmd("SADD", f"sb6:rivales:{puuid_ganador}", puuid_perdedor)
    redis_cmd("SADD", f"sb6:rivales:{puuid_perdedor}", puuid_ganador)


def guardar_pendiente_si_hay_rivales(match_id, jugadores_sb6):
    """Si hay participantes de #SB6 en equipos opuestos, guarda el cruce pendiente en Upstash."""
    if not UPSTASH_URL or not UPSTASH_TOKEN or not match_id:
        return
    equipos = set(j["team_id"] for j in jugadores_sb6)
    if len(equipos) < 2:
        return

    clave_match = f"sb6:match_procesado:{match_id}"
    if redis_cmd("GET", clave_match):
        return

    for j in jugadores_sb6:
        payload = json.dumps({
            "match_id": match_id,
            "plataforma": j["plataforma"],
            "participantes_sb6": [x["puuid"] for x in jugadores_sb6],
        })
        redis_cmd("SET", f"sb6:pendiente:{j['puuid']}", payload, "EX", "21600")


def resolver_pendiente_jugador(puuid, match_id_actual=None):
    """Si el jugador tenía un cruce pendiente de una partida anterior, consulta Match-V5 y suma el H2H."""
    if not UPSTASH_URL or not UPSTASH_TOKEN or not API_KEY:
        return
    raw = redis_cmd("GET", f"sb6:pendiente:{puuid}")
    if not raw:
        return

    try:
        pendiente = json.loads(raw)
    except Exception:
        redis_cmd("DEL", f"sb6:pendiente:{puuid}")
        return

    match_id = pendiente.get("match_id")
    if match_id_actual and str(match_id) == str(match_id_actual):
        return

    plataforma = pendiente.get("plataforma", "la1")
    participantes_sb6 = set(pendiente.get("participantes_sb6", []))
    ruta_continental = PLATAFORMA_A_RUTA.get(plataforma, "americas")
    match_id_completo = f"{plataforma.upper()}_{match_id}"

    clave_procesado = f"sb6:match_procesado:{match_id}"
    if redis_cmd("GET", clave_procesado):
        for p in participantes_sb6:
            redis_cmd("DEL", f"sb6:pendiente:{p}")
        return

    url = f"https://{ruta_continental}.api.riotgames.com/lol/match/v5/matches/{match_id_completo}"
    try:
        res = requests.get(url, headers={"X-Riot-Token": API_KEY}, timeout=5)
        if res.status_code == 200:
            info = res.json().get("info", {})
            duracion = info.get("gameDuration", 0)
            participantes_match = info.get("participants", [])

            if duracion >= 300:
                ganadores_sb6 = []
                perdedores_sb6 = []
                for pm in participantes_match:
                    p_id = pm.get("puuid")
                    if p_id in participantes_sb6:
                        if pm.get("win"):
                            ganadores_sb6.append(p_id)
                        else:
                            perdedores_sb6.append(p_id)

                for g in ganadores_sb6:
                    for per in perdedores_sb6:
                        registrar_victoria_h2h(g, per)

            redis_cmd("SET", clave_procesado, "1", "EX", "604800")
            for p in participantes_sb6:
                redis_cmd("DEL", f"sb6:pendiente:{p}")

        elif res.status_code == 404:
            pass
    except Exception:
        pass


# --- CARGA INICIAL DE DATOS ---
def cargar_campeones():
    try:
        v_res = requests.get("https://ddragon.leagueoflegends.com/api/versions.json", timeout=5)
        version = v_res.json()[0]
        c_res = requests.get(
            f"https://ddragon.leagueoflegends.com/cdn/{version}/data/es_AR/champion.json",
            timeout=5,
        )
        data = c_res.json().get("data", {})
        for info in data.values():
            CAMPEONES[int(info["key"])] = info["name"]
    except Exception as e:
        print(f"⚠️ No se pudo cargar DataDragon de campeones: {e}")


def cargar_participantes():
    ruta_csv = os.path.join(os.path.dirname(os.path.abspath(__file__)), ARCHIVO_CSV)
    if not os.path.exists(ruta_csv):
        print(f"❌ No se encontró {ARCHIVO_CSV}")
        return

    with open(ruta_csv, mode="r", encoding="utf-8-sig") as f:
        reader = csv.DictReader(f)
        for fila in reader:
            usuario_aurea = (fila.get("Usuario Aurea") or "").strip()
            streamer = (fila.get("Streamer") or "").strip()
            plataforma = (fila.get("Plataforma") or "").strip().lower()
            riot_id = (fila.get("Riot ID") or "").strip()
            puuid = (fila.get("PUUID") or "").strip()
            categoria = (fila.get("Categoria") or "").strip()

            if not puuid:
                continue

            streamer_final = streamer or usuario_aurea or riot_id.split("#")[0]
            PARTICIPANTES_PUUID[puuid] = {
                "riot_id": riot_id,
                "streamer": streamer_final,
                "aurea": usuario_aurea,
                "plataforma": plataforma,
                "categoria": categoria,
            }

            for alias in [streamer, usuario_aurea, riot_id, riot_id.split("#")[0]]:
                if alias:
                    ALIAS_A_PUUID[alias.lower()] = puuid

    print(f"✅ Cargados {len(PARTICIPANTES_PUUID)} participantes desde {ARCHIVO_CSV}")


cargar_campeones()
cargar_participantes()


# --- CONSULTAS DE ELO, WR, SESIÓN Y PARTIDA EN VIVO ---
def formatear_tag_categoria(categoria):
    """Tag principal al lado del streamer consultado."""
    if not categoria:
        return ""
    if categoria.upper() == "MOD":
        return "👑 MOD SBC "
    return f"[{categoria.upper()}] "


def formatear_tabla_sala(categoria):
    """Tag de tabla para aliados/enemigos en sala: (HIGH), (MID), (LOW) o (👑 MOD)."""
    cat = (categoria or "").strip().upper()
    if not cat:
        return ""
    if cat == "MOD":
        return " (👑 MOD)"
    return f" ({cat})"


def calcular_sesion_soloq(puuid, wins_actual, losses_actual):
    """Mantiene la sesión abierta mientras juegue; se resetea tras 6hs de inactividad."""
    if not UPSTASH_URL or not UPSTASH_TOKEN:
        return ""

    clave = f"sb6:sesion:{puuid}"
    raw = redis_cmd("GET", clave)

    if not raw:
        snapshot = json.dumps({"w": wins_actual, "l": losses_actual})
        redis_cmd("SET", clave, snapshot, "EX", str(INACTIVIDAD_SESION))
        CACHE_TTL_SESION[puuid] = time.time()
        return ""

    try:
        inicio = json.loads(raw)
        w_ini = int(inicio.get("w", wins_actual))
        l_ini = int(inicio.get("l", losses_actual))

        dw = max(0, wins_actual - w_ini)
        dl = max(0, losses_actual - l_ini)
        total_s = dw + dl

        redis_cmd("EXPIRE", clave, str(INACTIVIDAD_SESION))
        CACHE_TTL_SESION[puuid] = time.time()

        if total_s == 0:
            return ""

        wr_s = round((dw / total_s) * 100)
        return f" | Sesión: {dw}V-{dl}D ({wr_s}%)"
    except Exception:
        return ""

MAPA_SV = {
    "la1": "LAN",
    "la2": "LAS",
    "br1": "BR",
    "na1": "NA",
    "euw1": "EUW",
}

TIER_ORDEN = {
    "IRON": 0,
    "BRONZE": 1,
    "SILVER": 2,
    "GOLD": 3,
    "PLATINUM": 4,
    "EMERALD": 5,
    "DIAMOND": 6,
    "MASTER": 7,
    "GRANDMASTER": 7,
    "CHALLENGER": 7,
}
RANK_ORDEN = {"IV": 0, "III": 1, "II": 2, "I": 3}

def calcular_puntaje_elo(tier_raw, rank, lp):
    """Número único para ordenar de Hierro IV 0LP a Challenger."""
    base = TIER_ORDEN.get(tier_raw, -1)
    if base < 0:
        return -1
    if tier_raw in ("MASTER", "GRANDMASTER", "CHALLENGER"):
        return base * 400 + lp
    return base * 400 + RANK_ORDEN.get(rank, 0) * 100 + lp


def parsear_elo_recap(elo_str):
    """Convierte el Elo del recap a (tier, rank, lp, score)."""
    if not elo_str or elo_str == "Unranked":
        return "UNRANKED", "", 0, -1

    mapa_es_en = {
        "HIERRO": "IRON", "BRONCE": "BRONZE", "PLATA": "SILVER", "ORO": "GOLD",
        "PLATINO": "PLATINUM", "ESMERALDA": "EMERALD", "DIAMANTE": "DIAMOND",
        "MASTER": "MASTER", "GRANDMASTER": "GRANDMASTER", "CHALLENGER": "CHALLENGER",
    }

    partes = elo_str.replace("·", "").split()
    tier_raw = mapa_es_en.get(partes[0].upper(), partes[0].upper())
    rank = ""
    lp = 0

    for parte in partes[1:]:
        if parte.upper() in ("I", "II", "III", "IV"):
            rank = parte.upper()
        elif parte.isdigit():
            lp = int(parte)

    score = calcular_puntaje_elo(tier_raw, rank, lp)
    return tier_raw, rank, lp, score


def guardar_elo_redis(puuid, tier_raw, rank, lp, wins, losses, categoria):
    """Guarda el Elo numérico en Upstash para armar la tabla en el HTML."""
    if not UPSTASH_URL or not UPSTASH_TOKEN:
        return
    info_p = PARTICIPANTES_PUUID.get(puuid, {})
    plat = (info_p.get("plataforma") or "").lower()
    sv = MAPA_SV.get(plat, plat.upper() or "OTRO")
    cat = (categoria or "SIN_CAT").strip().upper()

    payload = {
        "puuid": puuid,
        "streamer": info_p.get("streamer", ""),
        "riot_id": info_p.get("riot_id", ""),
        "plataforma": plat,
        "sv": sv,
        "categoria": cat,
        "tier": tier_raw,
        "rank": "" if tier_raw in ("MASTER", "GRANDMASTER", "CHALLENGER") else rank,
        "lp": lp,
        "wins": wins,
        "losses": losses,
        "score": calcular_puntaje_elo(tier_raw, rank, lp),
        "updated_at": int(time.time()),
    }
    redis_cmd("HSET", "sb6:tabla_elo", puuid, json.dumps(payload))




def obtener_datos_soloq(puuid, plataforma, forzar_fresco=False):
    """Devuelve dict con categoria, elo_largo (con WR y sesión) y elo_corto (para sala)."""
    ahora = time.time()
    if not forzar_fresco and puuid in CACHE_ELO:
        datos_guardados, ts = CACHE_ELO[puuid]
        if ahora - ts < TIEMPO_CACHE_ELO and isinstance(datos_guardados, dict):
            return datos_guardados

    categoria = PARTICIPANTES_PUUID.get(puuid, {}).get("categoria", "")
    resultado = {
        "categoria": categoria,
        "largo": "Unranked",
        "corto": "Unranked",
    }

    # Caché compartida de Elo; vence después de 15 minutos.
    clave_cache_elo = f"sb6:elo:soloq:{puuid}"
    raw_cache_elo = redis_cmd("GET", clave_cache_elo)
    if not forzar_fresco and raw_cache_elo:
        try:
            elo_cacheado = json.loads(raw_cache_elo)
            resultado["largo"] = elo_cacheado
            resultado["corto"] = elo_cacheado
            CACHE_ELO[puuid] = (resultado, ahora)
            return resultado
        except (TypeError, ValueError):
            pass

    if not API_KEY:
        return resultado

    url = f"https://{plataforma}.api.riotgames.com/lol/league/v4/entries/by-puuid/{puuid}"
    headers = {"X-Riot-Token": API_KEY}

    try:
        res = requests.get(url, headers=headers, timeout=4)
        if res.status_code == 200:
            for entrada in res.json():
                if entrada.get("queueType") == "RANKED_SOLO_5x5":
                    tier_raw = entrada.get("tier", "").upper()
                    tier = ABREV_TIER.get(tier_raw, tier_raw.capitalize())
                    tier_c = ABREV_CORTA.get(tier_raw, tier[:2])
                    rank = entrada.get("rank", "")
                    lp = entrada.get("leaguePoints", 0)

                    # El WR y el resumen de sesión eran formato de torneo.
                    # wins = int(entrada.get("wins", 0))
                    # losses = int(entrada.get("losses", 0))
                    # total = wins + losses
                    # wr_texto = f" · {round((wins / total) * 100)}% WR" if total > 0 else ""
                    # sesion_texto = calcular_sesion_soloq(puuid, wins, losses)

                    if tier_raw in ("MASTER", "GRANDMASTER", "CHALLENGER"):
                        largo = f"{tier} {lp} LP"
                        corto = f"{tier_c} {lp}LP"
                    else:
                        largo = f"{tier} {rank} {lp} LP"
                        corto = f"{tier_c}{rank} {lp}LP"

                    resultado = {
                        "categoria": categoria,
                        "largo": largo,
                        "corto": corto,
                    }
                    # Esto guardaba datos para la tabla de Elo del torneo.
                    # guardar_elo_redis(puuid, tier_raw, rank, lp, wins, losses, categoria)
                    break
            CACHE_ELO[puuid] = (resultado, ahora)
            redis_cmd(
                "SET",
                clave_cache_elo,
                json.dumps(resultado["largo"]),
                "EX",
                str(TIEMPO_CACHE_ELO),
            )
    except Exception:
        pass

    return resultado


def formatear_respuesta_partida(estado, ahora, ts_guardado):
    """Devuelve rango, campeón propio y campeones de aliados/enemigos en la sala."""
    if not estado["en_partida"]:
        return f"⚪ @{estado['streamer']} ({estado['elo_principal']}) NO está en partida ahora."

    respuesta = (
        f"🟢 @{estado['streamer']} ({estado['elo_principal']}) "
        f"jugando {estado['champ_principal']}"
    )
    if estado["aliados"]:
        respuesta += f" | aliado : {', '.join(estado['aliados'])}"
    if estado["enemigos"]:
        respuesta += f" | vs: {', '.join(estado['enemigos'])}"

    if len(respuesta) > 480:
        respuesta = respuesta[:477] + "..."
    return respuesta


# --- RUTAS FLASK ---
@app.route("/")
def home():
    return f"Bot SoloBoom #SB6 activo. Participantes cargados: {len(PARTICIPANTES_PUUID)}"


@app.route("/check")
def check_soloq():
    if not API_KEY:
        return "⚠️ Falta configurar RIOT_API_KEY en el servidor."

    consulta = request.args.get("player", "").strip() or request.args.get("channel", "").strip()
    if not consulta:
        return "Uso: !queue <@Streamer o RiotID>"

    query = consulta.lower()
    puuid = ALIAS_A_PUUID.get(query) or ALIAS_A_PUUID.get(query.lstrip("@"))
    if not puuid:
        return f"❌ '{consulta}' no figura en la lista de participantes #SB6."

    datos = PARTICIPANTES_PUUID[puuid]
    url = f"https://{datos['plataforma']}.api.riotgames.com/lol/spectator/v5/active-games/by-summoner/{puuid}"
    try:
        res = requests.get(url, headers={"X-Riot-Token": API_KEY}, timeout=5)
    except Exception:
        return "⚠️ Error de conexión con Riot Games API. Intentá de nuevo en unos segundos."

    if res.status_code == 404:
        soloq = obtener_datos_soloq(puuid, datos["plataforma"])
        estado = {
            "en_partida": False,
            "streamer": datos["streamer"],
            "elo_principal": soloq["largo"],
            "champ_principal": "—",
            "aliados": [],
            "enemigos": [],
        }
        return formatear_respuesta_partida(estado, time.time(), time.time())

    if res.status_code != 200:
        return f"⚠️ Riot API respondió con estado {res.status_code}."

    participantes = res.json().get("participants", [])
    objetivo = next((p for p in participantes if p.get("puuid") == puuid), None)
    if objetivo is None:
        soloq = obtener_datos_soloq(puuid, datos["plataforma"])
        estado = {
            "en_partida": False,
            "streamer": datos["streamer"],
            "elo_principal": soloq["largo"],
            "champ_principal": "—",
            "aliados": [],
            "enemigos": [],
        }
        return formatear_respuesta_partida(estado, time.time(), time.time())

    soloq = obtener_datos_soloq(puuid, datos["plataforma"])
    equipo_objetivo = objetivo.get("teamId")
    champ_objetivo = CAMPEONES.get(objetivo.get("championId"), "?")
    aliados = []
    enemigos = []

    for participante in participantes:
        otro_puuid = participante.get("puuid")
        if otro_puuid == puuid or otro_puuid not in PARTICIPANTES_PUUID:
            continue

        otro_datos = PARTICIPANTES_PUUID[otro_puuid]
        otro_champ = CAMPEONES.get(participante.get("championId"), "?")
        texto = f"{otro_datos['streamer']} ({otro_champ})"

        if participante.get("teamId") == equipo_objetivo:
            aliados.append(texto)
        else:
            enemigos.append(f"@{texto}")

    estado = {
        "en_partida": True,
        "streamer": datos["streamer"],
        "elo_principal": soloq["largo"],
        "champ_principal": champ_objetivo,
        "aliados": aliados,
        "enemigos": enemigos,
    }
    return formatear_respuesta_partida(estado, time.time(), time.time())


# @app.route("/check")  # Flujo original de torneo conservado para restaurarlo.
def check_partida_torneo():
    if not API_KEY:
        return "⚠️ Falta configurar RIOT_API_KEY en el servidor."

    raw_query = request.args.get("player", "").strip()
    if not raw_query:
        raw_query = request.args.get("channel", "").strip()
    query = raw_query.lower()

    if not query:
        return "Uso: !queue <@Streamer o RiotID>"

    puuid_objetivo = ALIAS_A_PUUID.get(query) or ALIAS_A_PUUID.get(query.lstrip("@"))
    if not puuid_objetivo:
        return f"❌ '{raw_query}' no figura en la lista de participantes #SB6."

    ahora = time.time()

    if puuid_objetivo in CACHE_PARTIDA:
        estado_cache, ts_cache = CACHE_PARTIDA[puuid_objetivo]
        if ahora - ts_cache < TIEMPO_CACHE_PARTIDA:
            return formatear_respuesta_partida(estado_cache, ahora, ts_cache)

    datos_objetivo = PARTICIPANTES_PUUID[puuid_objetivo]
    plataforma = datos_objetivo["plataforma"]
    url = f"https://{plataforma}.api.riotgames.com/lol/spectator/v5/active-games/by-summoner/{puuid_objetivo}"

    try:
        res = requests.get(url, headers={"X-Riot-Token": API_KEY}, timeout=5)
    except Exception:
        return "⚠️ Error de conexión con Riot Games API. Intentá de nuevo en unos segundos."

    if res.status_code == 404:
        estaba_jugando = bool(CACHE_PARTIDA.get(puuid_objetivo, ({}, 0))[0].get("en_partida"))
        resolver_pendiente_jugador(puuid_objetivo, match_id_actual=None)
        soloq = obtener_datos_soloq(puuid_objetivo, plataforma, forzar_fresco=estaba_jugando)
        estado = {
            "en_partida": False,
            "streamer": datos_objetivo["streamer"],
            "riot_id": datos_objetivo["riot_id"],
            "categoria": soloq["categoria"],
            "elo_principal": soloq["largo"],
        }
        CACHE_PARTIDA[puuid_objetivo] = (estado, ahora)
        return formatear_respuesta_partida(estado, ahora, ahora)

    if res.status_code != 200:
        return f"⚠️ Riot API respondió con estado {res.status_code}."

    data_juego = res.json()
    match_id_actual = data_juego.get("gameId")
    game_length = data_juego.get("gameLength", 0)
    participantes_sala = data_juego.get("participants", [])

    jugadores_sb6_en_sala = []
    for p in participantes_sala:
        p_puuid = p.get("puuid")
        if p_puuid in PARTICIPANTES_PUUID:
            resolver_pendiente_jugador(p_puuid, match_id_actual=match_id_actual)
            datos_p = PARTICIPANTES_PUUID[p_puuid]
            nombre_champ = CAMPEONES.get(p.get("championId"), "?")
            soloq = obtener_datos_soloq(p_puuid, datos_p["plataforma"])
            jugadores_sb6_en_sala.append({
                "puuid": p_puuid,
                "team_id": p.get("teamId"),
                "streamer": datos_p["streamer"],
                "riot_id": datos_p["riot_id"],
                "plataforma": datos_p["plataforma"],
                "champ": nombre_champ,
                "categoria": soloq["categoria"],
                "elo_largo": soloq["largo"],
                "elo_corto": soloq["corto"],
            })

    guardar_pendiente_si_hay_rivales(match_id_actual, jugadores_sb6_en_sala)

    for jugador in jugadores_sb6_en_sala:
        aliados = []
        for otro in jugadores_sb6_en_sala:
            if otro["puuid"] != jugador["puuid"] and otro["team_id"] == jugador["team_id"]:
                tabla_otro = formatear_tabla_sala(otro.get("categoria"))
                aliados.append(f"@{otro['streamer']}{tabla_otro} [{otro['champ']} · {otro['elo_corto']}]")

        enemigos = []
        for otro in jugadores_sb6_en_sala:
            if otro["puuid"] != jugador["puuid"] and otro["team_id"] != jugador["team_id"]:
                tabla_otro = formatear_tabla_sala(otro.get("categoria"))
                enemigos.append(f"@{otro['streamer']}{tabla_otro} [{otro['champ']} · {otro['elo_corto']}]")

        estado_j = {
            "en_partida": True,
            "streamer": jugador["streamer"],
            "riot_id": jugador["riot_id"],
            "categoria": jugador["categoria"],
            "elo_principal": jugador["elo_largo"],
            "champ_principal": jugador["champ"],
            "game_length": game_length,
            "aliados": aliados,
            "enemigos": enemigos,
        }
        CACHE_PARTIDA[jugador["puuid"]] = (estado_j, ahora)

    estado_objetivo, ts_obj = CACHE_PARTIDA[puuid_objetivo]
    return formatear_respuesta_partida(estado_objetivo, ahora, ts_obj)


# @app.route("/versus")  # Historial H2H del torneo desactivado; handler conservado.
def check_versus():
    p1_raw = request.args.get("p1", "").strip()
    p2_raw = request.args.get("p2", "").strip()

    if not p2_raw and p1_raw:
        partes = [x for x in p1_raw.replace(" vs ", " ").replace(" VS ", " ").split() if x]
        if len(partes) >= 2:
            p1_raw, p2_raw = partes[0], partes[1]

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
    cat1 = formatear_tag_categoria(info1.get("categoria"))
    cat2 = formatear_tag_categoria(info2.get("categoria"))
    wins1, wins2 = obtener_h2h(puuid1, puuid2)

    if wins1 == 0 and wins2 == 0:
        return f"⚔️ @{info1['streamer']} {cat1}vs @{info2['streamer']} {cat2}: Todavía no registran enfrentamientos en contra en #SB6."

    return f"⚔️ Historial #SB6: @{info1['streamer']} {cat1}({wins1}) - ({wins2}) @{info2['streamer']} {cat2}".strip()


# @app.route("/historial")  # Historial del torneo desactivado; handler conservado.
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
    cat_obj = formatear_tag_categoria(info_obj.get("categoria"))
    rivales_puuids = redis_cmd("SMEMBERS", f"sb6:rivales:{puuid_obj}") or []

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
        return f"📜 @{info_obj['streamer']} {cat_obj}todavía no registra enfrentamientos en contra en #SB6."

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
        return f"📜 @{info_obj['streamer']} {cat_obj}todavía no registra enfrentamientos en contra en #SB6."

    lista_rivales.sort(key=lambda x: (x[0], x[1]), reverse=True)

    top_n = 8
    top_str = [f"@{nombre} ({w}-{l})" for _, w, l, nombre in lista_rivales[:top_n]]
    extra = len(lista_rivales) - top_n
    sufijo_extra = f" (+{extra} rivales más)" if extra > 0 else ""

    respuesta = (
        f"📜 Historial #SB6 de @{info_obj['streamer']} {cat_obj}(Global: {total_wins}V - {total_losses}D): "
        f"{', '.join(top_str)}{sufijo_extra}"
    )

    if len(respuesta) > 480:
        respuesta = respuesta[:477] + "..."

    return respuesta


# @app.route("/tabla_elo")  # Tabla de torneo desactivada; handler conservado.
def tabla_elo():
    ruta_recap = os.path.join(os.path.dirname(os.path.abspath(__file__)), "static", "recap_data.json")
    if not os.path.exists(ruta_recap):
        ruta_recap = os.path.join(os.path.dirname(os.path.abspath(__file__)), "recap_data.json")

    if not os.path.exists(ruta_recap):
        response = make_response(jsonify({}))
        response.headers["Access-Control-Allow-Origin"] = "*"
        return response

    with open(ruta_recap, "r", encoding="utf-8") as f:
        recap = json.load(f)

    grupos = {}  # { "LAN": { "HIGH": [...], "MID": [...], ... }, ... }

    for r in recap:
        sv = (r.get("region") or "OTRO").strip().upper()
        cat = (r.get("category") or "SIN_CAT").strip().upper()
        tier, rank, lp, score = parsear_elo_recap(r.get("elo", ""))

        grupos.setdefault(sv, {}).setdefault(cat, []).append({
            "streamer": r.get("streamer", ""),
            "riot_id": r.get("riotId", ""),
            "sv": sv,
            "categoria": cat,
            "tier": tier,
            "rank": rank,
            "lp": lp,
            "wins": r.get("wins", 0),
            "losses": r.get("losses", 0),
            "score": score,
        })

    for sv in grupos:
        for cat in grupos[sv]:
            grupos[sv][cat].sort(key=lambda x: x.get("score", -1), reverse=True)

    response = make_response(jsonify(grupos))
    response.headers["Access-Control-Allow-Origin"] = "*"
    return response


if __name__ == "__main__":
    port = int(os.environ.get("PORT", 5000))
    app.run(host="0.0.0.0", port=port)
