# discord-vc-bot

A small, self-hosted Discord bot that records voice-channel meetings and posts a speaker-labeled Markdown transcript (`YYYY-MM-DD_<meeting-name>.md`) once everyone leaves.

Everything runs locally on CPU with [`faster-whisper`](https://github.com/SYSTRAN/faster-whisper) — no external transcription APIs required. Default settings are tuned for German meetings with English technical terms, and any Whisper language/model can be configured in `.env`.

## What It Does

- **Scheduled Events:** Joins automatically when a Discord Scheduled Event starts (or when someone joins the voice channel around its start time) and uses the event title as the meeting name.
- **Auto-Leave:** Stops recording once all humans leave the voice channel (after a short grace period for reconnects), disconnects immediately, transcribes in the background, and uploads one `.md` file.
- **Regular Voice Channels (DAVE/E2EE):** Uses Pycord's native DAVE voice-receive support (`davey`), so regular voice channels and Stage channels both work.
- **Wall-Clock Aligned Audio:** Streams per-speaker 16 kHz mono WAV chunks directly to disk with timestamps so multi-speaker conversations stay in chronological order without using much RAM.

## Commands

| Command | Description |
| :--- | :--- |
| `/setup` | Set the watched voice channel(s), transcript output channel, and auto-record toggle (saved per server in SQLite). |
| `/meeting` | Create a Discord Scheduled Event linked to the bot (e.g. `start_time: "20:00"`, `"morgen 19:30"`, `"in 15m"`). |
| `/record` | Manually start recording an ad-hoc meeting (still stops automatically when everyone leaves). |
| `/stop` | Stop the active recording now and generate the transcript. |
| `/status` | Show the active recording or current server configuration. |

Native Discord Events (**Create Event** in the server sidebar) work automatically too:
- Add `#transcribe` (or `transcriber`) in an event description to record an event outside the watched channel.
- Add `#norecord` in an event description to skip recording a specific event.

## Quick Start

### 1. Discord Bot Setup

1. Create an application in the [Discord Developer Portal](https://discord.com/developers/applications) and copy **Bot → Token**.
2. Invite the bot with the `bot` and `applications.commands` scopes and these permissions:
   - **View Channels**, **Send Messages**, **Attach Files**, **Connect**
   - **Manage Events** *(optional, only needed for `/meeting`)*

No privileged gateway intents are required.

### 2. Configure & Run Locally

Requires Python 3.11+ and `libopus` (`sudo apt install libopus0` on Debian/Ubuntu).

```bash
git clone <your-repo-url>
cd discord-vc-bot
python3.11 -m venv .venv
source .venv/bin/activate
pip install -r requirements.txt
cp .env.example .env
```

Edit `.env` and set `DISCORD_TOKEN` (and optionally `COMMAND_GUILD_IDS` to your server ID for instant slash-command registration). Then start the bot:

```bash
python -m app.main
```

Or run with Docker Compose:

```bash
docker compose up --build
```

> **Note:** On the first transcription run, `faster-whisper` downloads the configured model into `data/models/` (default `large-v3`, ~3.1 GB; switch to `WHISPER_MODEL=large-v3-turbo` or `small` in `.env` for a smaller/faster footprint).

## Configuration

See [`.env.example`](.env.example) for all options. Key settings:

- `WHISPER_MODEL`: `large-v3` (highest local accuracy), `large-v3-turbo` (faster, smaller), `medium`, or `small`.
- `WHISPER_LANGUAGE`: ISO language code (default `de`; leave empty for auto-detect).
- `WHISPER_INITIAL_PROMPT`: Optional domain vocabulary hint (helpful for mixed-language tech terms).
- `TIMEZONE`: Used for transcript dates and filenames (default `Europe/Berlin`).
- `DELETE_RAW_AUDIO_AFTER_DAYS`: Automatically cleans up local WAV chunks on startup (default `3`, `0` to disable).
- `ENFORCE_PERMISSIONS`: Enabled by default (`true`); restricts commands to server owners, admins, Manage Server/Channels, or configured `MANAGER_*` IDs/roles.

## Privacy & Disclosure

Always inform participants that a voice channel is being recorded. The bot posts a public recording notice when a session starts. Raw audio, transcripts, and metadata stay locally under `data/sessions/` and are gitignored.

## Development

```bash
python -m compileall app tests
python -m unittest discover -v
```
