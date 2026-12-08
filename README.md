# Bot & Recap SoloBoom VI (#SB6) — Tracker en Vivo y Resumen del Torneo (Fanmade)

Herramienta comunitaria pensada para **Twitch**, **Kick** y la comunidad de **SoloBoom VI (#SB6)**. Combina un **tracker de partidas en vivo** para comandos de chat con una **web interactiva de Recap del torneo**, donde cada participante y espectador puede explorar estadísticas individuales, cruces entre jugadores, récords globales y descargar tarjetas listas para compartir.

---

## ⚠️ Aviso Legal (Disclaimer)

* **Proyecto no oficial (Fanmade):** Esta aplicación fue creada de manera independiente por un fan con fines exclusivamente informativos y de entretenimiento para la comunidad.
* **Sin relación oficial:** Este repositorio **no representa**, no está respaldado, administrado ni vinculado oficialmente con la organización del evento **SoloBoom**, **Aurea**, **Red Bull**, **BONOXS** ni con ningún miembro de su equipo.
* **Datos públicos:** Toda la información utilizada proviene exclusivamente de fuentes públicas abiertas (tablas públicas de participantes del evento y datos públicos de partidas a través de la API oficial de Riot Games).
* **Propiedad intelectual:** *League of Legends* y sus recursos asociados son propiedad de **Riot Games, Inc.** Este proyecto no está afiliado ni patrocinado por Riot Games.

---

## ✨ ¿Qué incluye el proyecto?

### 1. 🏆 Web Interactiva de Recap (`#SB6`)
* **Recap Individual por Jugador:**
  * Buscador instantáneo por nombre de streamer, Riot ID o división (`High`, `Mid`, `Low`, `Mod`).
  * **Revelado progresivo en 3 etapas** con efectos de sonido desactivables (ideal para reaccionar en vivo en stream):
    1. *Etapa 1:* Partidas totales, Winrate, KDA, horas de vicio, mejor partida y perfil horario dominante.
    2. *Etapa 2:* Top 3 campeones más jugados con partidas, winrate y totales de K/D/A.
    3. *Etapa 3:* Historial H2H global contra `#SB6`, mejor compañero de dúo, víctima favorita, némesis y logro destacado del torneo.
  * **Descarga directa en PNG (Canvas 2D nativo)** en formato **Story** (vertical) o **Banner** (horizontal).
* **Estadísticas Globales del Torneo:**
  * Totales acumulados de partidas, winrate promedio, horas jugadas, cruces H2H, kills/muertes globales y distribución por franja horaria (GMT-3).
  * Top 5 campeones más jugados del evento y **Hall of Fame** con los récords individuales y de dúos.
* **Ranking de Horas Jugadas (Tabla de Vicio):**
  * Podio Top 3, filtros por división (`Todos`, `High`, `Mid`, `Low`, `Mods`) y descarga del Top 10 en PNG.

### 2. 📡 Tracker de Partidas en Vivo (Bot para Chat)
* Muestra si el participante se encuentra en partida en vivo y los minutos transcurridos.
* Indica el campeón elegido y su liga/LP actuales.
* Detecta cruces en tiempo real con otros participantes del evento dentro de la misma sala (aliados o rivales).
* Compatible con **Nightbot**, **StreamElements** y **BotRix**.

---

## 🔗 Accesos Directos a la Web

* **Buscador Principal:** `https://bot-soloboom.onrender.com/`
* **Recap directo de un jugador:** `https://bot-soloboom.onrender.com/?player=NOMBRE_STREAMER`
* **Estadísticas Globales:** `https://bot-soloboom.onrender.com/?view=global`
* **Ranking de Horas:** `https://bot-soloboom.onrender.com/?view=hours`

---

## 💬 Uso en Chats (Modo Canal)

* **Nightbot / BotRix (Twitch) — Cola en vivo:**
  ```text
  !addcom !queue $(urlfetch https://bot-soloboom.onrender.com/check?player=$(channel))
  ```

* **StreamElements (Twitch) — Cola en vivo:**
  ```text
  !command add !queue $(customapi https://bot-soloboom.onrender.com/check?player=$(channel))
  ```

* **Comando para compartir el Recap en el chat:**
  ```text
  !addcom !recap Mirá mi recap oficial de SoloBoom VI acá: https://bot-soloboom.onrender.com/?player=$(channel)
  ```

---

## 🛠️ Estructura del Proyecto

* `index_2.html` — Interfaz principal del Recap, vistas globales, ranking de horas y motor de exportación a PNG.
* `recap_data.json` — Datos individuales procesados por participante.
* `torneo_stats.json` — Estadísticas globales acumuladas, franjas horarias y récords del Hall of Fame.
* Generador Python — Script encargado de consultar la API de Riot Games en horario oficial del torneo (`GMT-3`) y actualizar ambos JSON automáticamente.