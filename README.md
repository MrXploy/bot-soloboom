# Bot SoloBoom VI — Tracker de Partidas en Vivo (Fanmade)

Herramienta comunitaria pensada para integrar en chats de **Twitch** y **Kick**, permitiendo consultar en tiempo real si un participante del evento está jugando, qué campeón utiliza, su rango actual y si coincide en la misma partida con otros participantes (como aliados o rivales).

---

## ⚠️ Aviso Legal (Disclaimer)

* **Proyecto no oficial (Fanmade):** Esta aplicación fue creada de manera independiente por un fan con fines exclusivamente informativos y de entretenimiento para la comunidad.
* **Sin relación oficial:** Este repositorio **no representa**, no está respaldado, administrado ni vinculado oficialmente con la organización del evento **SoloBoom**, **Aurea** ni con ningún miembro de su equipo.
* **Datos públicos:** Toda la información utilizada proviene exclusivamente de fuentes públicas abiertas (tablas públicas de participantes del evento y datos públicos de partidas a través de la API oficial de Riot Games).
* **Propiedad intelectual:** *League of Legends* y sus recursos asociados son propiedad de **Riot Games, Inc.** Este proyecto no está afiliado ni patrocinado por Riot Games.

---

## ✨ ¿Qué hace?

* Muestra si el participante se encuentra en partida en vivo y los minutos transcurridos.
* Indica el campeón elegido y su liga/LP actuales.
* Detecta cruces en tiempo real con otros participantes del evento dentro de la misma sala.
* Compatible con **Nightbot**, **StreamElements** y **BotRix**.

---

## 💬 Uso en Chats (Modo Canal)

* **Nightbot (Twitch):**
  ```text
  !addcom !queue $(urlfetch [https://bot-soloboom.onrender.com/check?player=$(channel](https://bot-soloboom.onrender.com/check?player=$(channel)))