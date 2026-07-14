<a href="https://discord.gg/wRCgB7vBQv">
    <img src="https://img.shields.io/discord/811542332678996008?color=7289DA&label=Support&logo=discord&style=for-the-badge" alt="Discord">
</a>

# Vocard Bot
Vocard is a highly customizable Discord music bot, designed to deliver a user-friendly experience. It offers support for a wide range of streaming platforms including Youtube, Soundcloud, Spotify, Twitch, and more.

## Features
* Fast song loading
* Works with slash and message commands
* Lightweight design
* Smooth playback
* Clean and nice interface
* Supports many music platforms (YouTube, SoundCloud, Spotify, Apple Music etc.)
* Built-in playlist support
* Fully customizable settings
* Lyrics support
* Various sound effects
* Multiple languages available
* Easy to update
* Supports docker
* [One Click Installer](https://github.com/ChocoMeow/Vocard-Installer)
* [Premium dashboard](https://github.com/ChocoMeow/Vocard-Dashboard)

## Ginko Sora Companion Features
On top of everything above, this build also includes AI-companion features
ported from the "Ginko Sora" (Anedeshi) bot, so Vocard can double as a
music + companion bot. Nothing from the original Vocard was removed — these
are new commands living in `cogs/companion.py` / `voicelink/companion.py`:

* `/chat` — talk with Ginko Sora, a calm, quietly caring AI personality
  powered by a **local Ollama model** (no OpenAI subscription needed)
* `/memory` and `/resetmemory` — long-term memory of favorite games, music,
  hobbies, and nicknames, stored in the same MongoDB Vocard already uses
* `/hug`, `/pat`, `/headpat`, `/cuddle` — fun interaction commands written
  in Ginko Sora's voice
* `/reminder` — set a reminder, delivered back to the channel when it's due
* `/weather` — current weather via Open-Meteo (no API key required)
* `/translate` — quick text translation
* `/userinfo`, `/serverinfo`, `/avatar` — everyday utility commands
* `/setwelcome`, `/setleave`, `/welcometoggle` — admin-configurable welcome
  and leave messages, written in Ginko Sora's voice by default
* Relationship growth — Ginko Sora gets subtly warmer the more a user talks
  with her (Stranger → Acquaintance → Friend → Close Friend), based on
  `/chat` interaction count, while always keeping her calm tsundere core

### Setup
1. Install and run [Ollama](https://ollama.com) locally, then pull a model:
   ```bash
   ollama pull qwen3:4b
   ollama serve
   ```
2. Add a `"companion"` block to your `settings.json` (see
   `settings Example.json` for the full list of options — `ollama_url`,
   `ollama_model`, `ollama_temperature`, etc.). Set `"enable": false` there
   to turn the companion features off entirely without touching anything
   else in the bot.
3. No extra Python packages are required — the companion features reuse
   Vocard's existing `aiohttp` (for talking to Ollama/weather/translate) and
   `motor`/MongoDB (for memory, conversations, and reminders) dependencies.

## Screenshot
![features](https://github.com/user-attachments/assets/2a1baf75-d1c8-41d1-a66f-7011e96d5feb)

### Quick Start with Docker Compose
The easiest way to run everything (bot + MongoDB + Lavalink + Ollama) at
once is the included `docker-compose.yml`:

```bash
# 1. Edit settings.json and set your bot token + client ID
#    (it's already wired to talk to mongo/lavalink/ollama by service name)

# 2. Build and start everything
docker compose up -d --build

# 3. Pull the AI model once Ollama's container is up
docker compose exec ollama ollama pull qwen3:4b

# 4. Watch the bot's logs
docker compose logs -f vocard
```

This starts four containers: `vocard` (the bot), `vocard-mongo` (MongoDB),
`vocard-lavalink` (music playback, pre-configured via `lavalink/application.yml`),
and `vocard-ollama` (local AI for `/chat`). If your machine has an NVIDIA GPU,
uncomment the GPU section in `docker-compose.yml` for faster AI responses.

> Note: YouTube frequently changes how it blocks bots. If `/play` with
> YouTube links/search stops working, check the
> [Lavalink plugins list](https://github.com/lavalink-devs/Lavalink#plugins)
> for the current youtube-source plugin and add it to `lavalink/application.yml`.

## Requirements
* [Python 3.11+](https://www.python.org/downloads/)
* [Lavalink Server (Requires 4.0.0+)](https://github.com/freyacodes/Lavalink)

## Setup
Please see the [Setup Page](https://docs.vocard.xyz/latest/bot/setup) in the docs to run this bot yourself!

## Need Help?
Join the [Vocard Support Discord](https://discord.gg/wRCgB7vBQv) for help or questions.

