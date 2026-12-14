from __future__ import annotations

import os
import re
from dataclasses import dataclass, field
from pathlib import Path
from typing import Literal

from dotenv import load_dotenv


def _bool_env(name: str, default: bool) -> bool:
    value = os.getenv(name)
    if value is None:
        return default
    return value.strip().lower() in {"1", "true", "yes", "y", "on"}


def _int_env(name: str, default: int) -> int:
    value = os.getenv(name)
    if value is None or value.strip() == "":
        return default
    return int(value)


def _float_env(name: str, default: float) -> float:
    value = os.getenv(name)
    if value is None or value.strip() == "":
        return default
    return float(value)


def _optional_int_env(name: str) -> int | None:
    value = os.getenv(name)
    if value is None or value.strip() == "":
        return None
    return int(value.strip())


def _str_list_env(name: str) -> list[str]:
    value = os.getenv(name, "")
    return [item.strip() for item in value.split(",") if item.strip()]


def _int_list_env(name: str) -> list[int]:
    return [int(item) for item in _str_list_env(name)]


@dataclass(slots=True)
class Settings:
    discord_token: str | None = None
    command_guild_ids: list[int] | None = None

    watch_voice_channel_ids: list[int] = field(default_factory=list)
    transcript_channel_id: int | None = None
    auto_record_events: bool = True
    empty_channel_grace_seconds: int = 20
    no_show_timeout_seconds: int = 600
    timezone: str = "Europe/Berlin"

    data_dir: Path = Path("data")
    sessions_dir: Path = Path("data/sessions")
    models_dir: Path = Path("data/models")
    database_path: Path = Path("data/sessions.sqlite3")

    enforce_permissions: bool = True
    manager_user_ids: list[int] = field(default_factory=list)
    manager_role_ids: list[int] = field(default_factory=list)
    manager_role_names: list[str] = field(default_factory=list)

    transcriber: Literal["faster-whisper", "none"] = "faster-whisper"
    whisper_model: str = "large-v3"
    whisper_device: str = "cpu"
    whisper_compute_type: str = "int8"
    whisper_cpu_threads: int = 8
    whisper_language: str | None = "de"
    whisper_beam_size: int = 5
    whisper_initial_prompt: str | None = (
        "Deutsches Tech- und Startup-Meeting mit englischen Fachbegriffen "
        "(AI, Agents, LLM, SaaS, Startup, Product, Roadmap, Deployment, API, Codebase, Pitch, Feature)."
    )
    vad_filter: bool = True
    vad_min_silence_ms: int = 1500
    condition_on_previous_text: bool = False
    word_timestamps: bool = False

    speaker_silence_split_seconds: float = 2.0
    max_chunk_seconds: float = 300.0
    delete_raw_audio_after_days: int = 3
    max_upload_mb: int = 20
    log_level: str = "INFO"

    recording_notice: str = (
        "Aufnahme gestartet. Nach dem Meeting wird das Transkript als Markdown-Datei gepostet."
    )

    def ensure_dirs(self) -> None:
        self.data_dir.mkdir(parents=True, exist_ok=True)
        self.sessions_dir.mkdir(parents=True, exist_ok=True)
        self.models_dir.mkdir(parents=True, exist_ok=True)
        self.database_path.parent.mkdir(parents=True, exist_ok=True)

    def require_token(self) -> str:
        if not self.discord_token or self.discord_token == "replace-me":
            raise RuntimeError("DISCORD_TOKEN is required. Copy .env.example to .env and set it.")
        token = self.discord_token.strip()
        if token.lower().startswith("bot "):
            raise RuntimeError("DISCORD_TOKEN must be the raw bot token. Remove the leading 'Bot '.")
        if re.fullmatch(r"[0-9a-fA-F]{64}", token):
            raise RuntimeError(
                "DISCORD_TOKEN looks like the application public key. Use Developer Portal > Bot > Token."
            )
        if "." not in token:
            raise RuntimeError(
                "DISCORD_TOKEN does not look like a Discord bot token. "
                "You may have pasted the client secret, application ID, or public key. "
                "Use Developer Portal > Bot > Token."
            )
        return token


def load_settings() -> Settings:
    load_dotenv(override=False)
    data_dir = Path(os.getenv("DATA_DIR", "data"))
    sessions_dir = Path(os.getenv("SESSIONS_DIR", str(data_dir / "sessions")))
    models_dir = Path(os.getenv("MODELS_DIR", str(data_dir / "models")))
    database_path = Path(os.getenv("DATABASE_PATH", str(data_dir / "sessions.sqlite3")))
    command_guild_ids = _int_list_env("COMMAND_GUILD_IDS")

    raw_language = os.getenv("WHISPER_LANGUAGE")
    whisper_language = "de" if raw_language is None else (raw_language.strip() or None)

    raw_prompt = os.getenv("WHISPER_INITIAL_PROMPT")
    default_prompt = (
        "Deutsches Tech- und Startup-Meeting mit englischen Fachbegriffen "
        "(AI, Agents, LLM, SaaS, Startup, Product, Roadmap, Deployment, API, Codebase, Pitch, Feature)."
    )
    whisper_initial_prompt = default_prompt if raw_prompt is None else (raw_prompt.strip() or None)

    return Settings(
        discord_token=os.getenv("DISCORD_TOKEN"),
        command_guild_ids=command_guild_ids or None,
        watch_voice_channel_ids=_int_list_env("WATCH_VOICE_CHANNEL_IDS"),
        transcript_channel_id=_optional_int_env("TRANSCRIPT_CHANNEL_ID"),
        auto_record_events=_bool_env("AUTO_RECORD_EVENTS", True),
        empty_channel_grace_seconds=_int_env("EMPTY_CHANNEL_GRACE_SECONDS", 20),
        no_show_timeout_seconds=_int_env("NO_SHOW_TIMEOUT_SECONDS", 600),
        timezone=os.getenv("TIMEZONE", "Europe/Berlin").strip() or "Europe/Berlin",
        data_dir=data_dir,
        sessions_dir=sessions_dir,
        models_dir=models_dir,
        database_path=database_path,
        enforce_permissions=_bool_env("ENFORCE_PERMISSIONS", True),
        manager_user_ids=_int_list_env("MANAGER_USER_IDS"),
        manager_role_ids=_int_list_env("MANAGER_ROLE_IDS"),
        manager_role_names=_str_list_env("MANAGER_ROLE_NAMES"),
        transcriber=os.getenv("TRANSCRIBER", "faster-whisper"),  # type: ignore[arg-type]
        whisper_model=os.getenv("WHISPER_MODEL", "large-v3").strip() or "large-v3",
        whisper_device=os.getenv("WHISPER_DEVICE", "cpu").strip() or "cpu",
        whisper_compute_type=os.getenv("WHISPER_COMPUTE_TYPE", "int8").strip() or "int8",
        whisper_cpu_threads=_int_env("WHISPER_CPU_THREADS", 8),
        whisper_language=whisper_language,
        whisper_beam_size=_int_env("WHISPER_BEAM_SIZE", 5),
        whisper_initial_prompt=whisper_initial_prompt,
        vad_filter=_bool_env("VAD_FILTER", True),
        vad_min_silence_ms=_int_env("VAD_MIN_SILENCE_MS", 1500),
        condition_on_previous_text=_bool_env("CONDITION_ON_PREVIOUS_TEXT", False),
        word_timestamps=_bool_env("WORD_TIMESTAMPS", False),
        speaker_silence_split_seconds=_float_env("SPEAKER_SILENCE_SPLIT_SECONDS", 2.0),
        max_chunk_seconds=_float_env("MAX_CHUNK_SECONDS", 300.0),
        delete_raw_audio_after_days=_int_env("DELETE_RAW_AUDIO_AFTER_DAYS", 3),
        max_upload_mb=_int_env("MAX_UPLOAD_MB", 20),
        log_level=os.getenv("LOG_LEVEL", "INFO"),
        recording_notice=os.getenv(
            "RECORDING_NOTICE",
            "Aufnahme gestartet. Nach dem Meeting wird das Transkript als Markdown-Datei gepostet.",
        ),
    )


settings = load_settings()
