"""
utils/store.py  —  The bot's database.

One SQLite file in DATA_DIR, shared by the cogs that need to remember things
across restarts. Every query here touches a handful of rows, so they run
directly on the event loop rather than in a thread.
"""

from __future__ import annotations

import sqlite3
from pathlib import Path
from typing import Optional

from config import DATA_DIR

_SCHEMA = """
CREATE TABLE IF NOT EXISTS quotes (
    id          INTEGER PRIMARY KEY AUTOINCREMENT,
    guild_id    INTEGER NOT NULL,
    channel_id  INTEGER NOT NULL,
    message_id  INTEGER NOT NULL,
    author_id   INTEGER NOT NULL,
    author_name TEXT    NOT NULL,
    content     TEXT    NOT NULL,
    jump_url    TEXT    NOT NULL,
    said_at     INTEGER NOT NULL,
    saved_by    INTEGER NOT NULL,
    UNIQUE (guild_id, message_id)
);
CREATE TABLE IF NOT EXISTS seen_giveaways (
    id INTEGER PRIMARY KEY
);
CREATE TABLE IF NOT EXISTS game_nights (
    id         INTEGER PRIMARY KEY AUTOINCREMENT,
    guild_id   INTEGER NOT NULL,
    channel_id INTEGER NOT NULL,
    message_id INTEGER NOT NULL UNIQUE,
    creator_id INTEGER NOT NULL,
    games      TEXT    NOT NULL,           -- JSON list of names
    times      TEXT    NOT NULL,           -- JSON list of Unix timestamps
    closes_at  INTEGER NOT NULL,
    status     TEXT    NOT NULL DEFAULT 'open'
);
CREATE TABLE IF NOT EXISTS game_night_votes (
    night_id INTEGER NOT NULL REFERENCES game_nights (id),
    user_id  INTEGER NOT NULL,
    kind     TEXT    NOT NULL,             -- 'game' or 'time'
    choice   INTEGER NOT NULL,             -- index into that list
    PRIMARY KEY (night_id, user_id, kind, choice)
);
"""

_connection: Optional[sqlite3.Connection] = None


def connect(path: str | Path) -> sqlite3.Connection:
    connection = sqlite3.connect(path)
    connection.row_factory = sqlite3.Row
    connection.executescript(_SCHEMA)
    return connection


def database() -> sqlite3.Connection:
    """The shared connection, opened on first use."""
    global _connection
    if _connection is None:
        folder = Path(DATA_DIR)
        folder.mkdir(parents=True, exist_ok=True)
        _connection = connect(folder / "magpie.db")
    return _connection
