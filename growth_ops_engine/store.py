"""SQLite-backed transactional store for workflow items, people/roles, and approval audit history."""

from __future__ import annotations

import datetime as dt
import json
import pathlib
import sqlite3
import uuid
from typing import Any

SCHEMA = """
CREATE TABLE IF NOT EXISTS people (
    name TEXT PRIMARY KEY,
    roles TEXT NOT NULL,
    slack_user_id TEXT UNIQUE
);

CREATE TABLE IF NOT EXISTS items (
    id TEXT PRIMARY KEY,
    kind TEXT NOT NULL,
    state TEXT NOT NULL,
    parent_id TEXT,
    market TEXT,
    data TEXT NOT NULL,
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS approvals (
    id TEXT PRIMARY KEY,
    item_id TEXT NOT NULL,
    action TEXT NOT NULL,
    from_state TEXT NOT NULL,
    to_state TEXT NOT NULL,
    person TEXT NOT NULL,
    action_key TEXT NOT NULL UNIQUE,
    reason_code TEXT,
    note TEXT,
    ai_version TEXT,
    human_version TEXT,
    at TEXT NOT NULL
);
"""


def now_iso() -> str:
    return dt.datetime.now(dt.UTC).isoformat(timespec="seconds")


def new_id(prefix: str = "itm") -> str:
    return f"{prefix}_{uuid.uuid4().hex[:10]}"


class Store:
    def __init__(self, db_path: pathlib.Path | str = ":memory:"):
        self.db_path = str(db_path)
        if self.db_path != ":memory:":
            pathlib.Path(self.db_path).parent.mkdir(parents=True, exist_ok=True)
        self.conn = sqlite3.connect(self.db_path)
        self.conn.row_factory = sqlite3.Row
        self.conn.executescript(SCHEMA)
        self.conn.commit()

    def close(self) -> None:
        self.conn.close()

    def one(self, sql: str, params: tuple[Any, ...] = ()) -> dict[str, Any] | None:
        row = self.conn.execute(sql, params).fetchone()
        return dict(row) if row else None

    def query(self, sql: str, params: tuple[Any, ...] = ()) -> list[dict[str, Any]]:
        return [dict(r) for r in self.conn.execute(sql, params).fetchall()]

    def upsert_person(self, name: str, roles: list[str], slack_user_id: str | None = None) -> None:
        self.conn.execute(
            "INSERT INTO people (name, roles, slack_user_id) VALUES (?, ?, ?) "
            "ON CONFLICT(name) DO UPDATE SET roles=excluded.roles, slack_user_id=excluded.slack_user_id",
            (name, json.dumps(sorted(set(roles))), slack_user_id),
        )
        self.conn.commit()

    def create_item(
        self,
        kind: str,
        state: str,
        data: dict[str, Any],
        *,
        item_id: str | None = None,
        parent_id: str | None = None,
        market: str | None = None,
    ) -> dict[str, Any]:
        iid = item_id or new_id(kind[:3])
        ts = now_iso()
        self.conn.execute(
            "INSERT INTO items (id, kind, state, parent_id, market, data, created_at, updated_at) "
            "VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
            (iid, kind, state, parent_id, market, json.dumps(data), ts, ts),
        )
        self.conn.commit()
        return self.get_item(iid)  # type: ignore[return-value]

    def get_item(self, item_id: str) -> dict[str, Any] | None:
        return self.one("SELECT * FROM items WHERE id = ?", (item_id,))

    def items(self, *, kind: str | None = None, parent_id: str | None = None) -> list[dict[str, Any]]:
        clauses, params = [], []
        if kind:
            clauses.append("kind = ?")
            params.append(kind)
        if parent_id:
            clauses.append("parent_id = ?")
            params.append(parent_id)
        where = f" WHERE {' AND '.join(clauses)}" if clauses else ""
        return self.query(f"SELECT * FROM items{where} ORDER BY created_at, id", tuple(params))
