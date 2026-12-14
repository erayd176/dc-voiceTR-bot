from __future__ import annotations

import sqlite3
from pathlib import Path

SCHEMA = """
CREATE TABLE IF NOT EXISTS sessions (
    guild_id INTEGER NOT NULL,
    session_id TEXT NOT NULL,
    meeting_name TEXT NOT NULL DEFAULT 'Meeting',
    scheduled_event_id INTEGER,
    voice_channel_id INTEGER NOT NULL,
    voice_channel_name TEXT NOT NULL,
    text_channel_id INTEGER NOT NULL,
    text_channel_name TEXT NOT NULL,
    started_by INTEGER NOT NULL,
    started_by_name TEXT NOT NULL,
    output_dir TEXT NOT NULL,
    status TEXT NOT NULL,
    error TEXT,
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL,
    PRIMARY KEY (guild_id, session_id)
);

CREATE TABLE IF NOT EXISTS guild_config (
    guild_id INTEGER PRIMARY KEY,
    transcript_channel_id INTEGER,
    watch_voice_channel_ids TEXT NOT NULL DEFAULT '[]',
    auto_record_events INTEGER NOT NULL DEFAULT 1,
    updated_at TEXT NOT NULL
);
"""


def connect(db_path: Path) -> sqlite3.Connection:
    db_path.parent.mkdir(parents=True, exist_ok=True)
    connection = sqlite3.connect(db_path)
    connection.row_factory = sqlite3.Row
    return connection


def init_db(db_path: Path) -> None:
    with connect(db_path) as connection:
        connection.executescript(SCHEMA)
        _migrate_sessions_table(connection)


def _migrate_sessions_table(connection: sqlite3.Connection) -> None:
    columns = {
        row["name"]
        for row in connection.execute("PRAGMA table_info(sessions)").fetchall()
    }
    if "meeting_name" not in columns:
        connection.execute(
            "ALTER TABLE sessions ADD COLUMN meeting_name TEXT NOT NULL DEFAULT 'Meeting'"
        )
    if "scheduled_event_id" not in columns:
        connection.execute("ALTER TABLE sessions ADD COLUMN scheduled_event_id INTEGER")
