"""Durable queue for managed-bot offer cards delivered by the master bot."""
from __future__ import annotations

import sqlite3
from pathlib import Path


DB_PATH = Path(__file__).resolve().parent / "data" / "admin_relay.sqlite3"


class AdminRelay:
    def __init__(self, path: Path = DB_PATH) -> None:
        self.path = path
        self.path.parent.mkdir(parents=True, exist_ok=True)
        with self._connect() as connection:
            connection.execute(
                """CREATE TABLE IF NOT EXISTS offer_cards (
                    bot_user_id INTEGER NOT NULL,
                    offer_id INTEGER NOT NULL,
                    html TEXT NOT NULL,
                    status TEXT NOT NULL,
                    version INTEGER NOT NULL DEFAULT 1,
                    delivered_version INTEGER NOT NULL DEFAULT 0,
                    admin_message_id INTEGER,
                    PRIMARY KEY (bot_user_id, offer_id)
                )"""
            )

    def _connect(self) -> sqlite3.Connection:
        connection = sqlite3.connect(self.path, timeout=10)
        connection.row_factory = sqlite3.Row
        return connection

    def queue_card(self, bot_user_id: int, offer_id: int, html: str, status: str) -> None:
        with self._connect() as connection:
            connection.execute(
                """INSERT INTO offer_cards (bot_user_id, offer_id, html, status)
                   VALUES (?, ?, ?, ?)
                   ON CONFLICT(bot_user_id, offer_id) DO UPDATE SET
                       html=excluded.html, status=excluded.status,
                       version=offer_cards.version + 1""",
                (bot_user_id, offer_id, html, status),
            )

    def pending_cards(self, limit: int = 50) -> list[sqlite3.Row]:
        with self._connect() as connection:
            return connection.execute(
                """SELECT * FROM offer_cards WHERE version > delivered_version
                   ORDER BY bot_user_id, offer_id LIMIT ?""",
                (limit,),
            ).fetchall()

    def mark_delivered(self, bot_user_id: int, offer_id: int, version: int, message_id: int) -> None:
        with self._connect() as connection:
            connection.execute(
                """UPDATE offer_cards SET delivered_version=?, admin_message_id=?
                   WHERE bot_user_id=? AND offer_id=? AND delivered_version < ?""",
                (version, message_id, bot_user_id, offer_id, version),
            )
