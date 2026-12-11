"""Append-only, file-locked cross-channel decision log with 7-day expiry.

Design rules:
  * Append-only CSV: nothing is ever overwritten or deleted; a decision appends a new row.
  * Every write holds an exclusive `fcntl.flock` lock around read-check-append so concurrent
    scheduled agent runs cannot drop or duplicate rows.
  * `propose()` skips an id that is already decided or still open (undecided & not expired).
  * `expires_on = date + expiry_days` (default 7). Undecided past expiry, an item drops off
    `open_items()` and is never shipped late.
  * `open_items()` ranks highest weekly `stake_usd` first so weekly executive digests stay capped.
"""

from __future__ import annotations

import contextlib
import csv
import datetime as dt
import fcntl
import os
import pathlib
from typing import Any

COLS = [
    "date",
    "channel",
    "job",
    "id",
    "proposal",
    "recommendation",
    "stake_usd",
    "reviewer",
    "expires_on",
    "decision",
    "decided_on",
]
DEFAULT_EXPIRY_DAYS = 7


def _as_date(value: Any) -> dt.date | None:
    if isinstance(value, dt.date):
        return value
    try:
        return dt.date.fromisoformat(str(value).strip()[:10])
    except ValueError:
        return None


def _as_float(value: Any, default: float = 0.0) -> float:
    try:
        return float(value)
    except (TypeError, ValueError):
        return default


class DecisionLog:
    def __init__(self, path: pathlib.Path | str, *, expiry_days: int = DEFAULT_EXPIRY_DAYS):
        self.path = pathlib.Path(path)
        self.expiry_days = expiry_days

    @contextlib.contextmanager
    def _locked(self):
        self.path.parent.mkdir(parents=True, exist_ok=True)
        with open(str(self.path) + ".lock", "a") as lk:
            fcntl.flock(lk, fcntl.LOCK_EX)
            try:
                yield
            finally:
                fcntl.flock(lk, fcntl.LOCK_UN)

    def read_rows(self) -> list[dict[str, str]]:
        if not self.path.is_file() or self.path.stat().st_size == 0:
            return []
        with open(self.path, newline="", encoding="utf-8") as fh:
            return list(csv.DictReader(fh))

    def _append(self, rows: list[dict[str, Any]]) -> None:
        is_new = not self.path.is_file() or self.path.stat().st_size == 0
        with open(self.path, "a", newline="", encoding="utf-8") as fh:
            writer = csv.DictWriter(fh, fieldnames=COLS, extrasaction="ignore")
            if is_new:
                writer.writeheader()
            for r in rows:
                writer.writerow({k: ("" if r.get(k) is None else r.get(k)) for k in COLS})
            fh.flush()
            os.fsync(fh.fileno())

    def _state(self, rows: list[dict[str, str]]) -> dict[str, dict[str, Any]]:
        out: dict[str, dict[str, Any]] = {}
        for r in rows:
            s = out.setdefault(r["id"], {"proposal": None, "decision": None})
            if (r.get("decision") or "").strip():
                s["decision"] = r
            else:
                s["proposal"] = r
        return out

    def _is_open(self, state: dict[str, Any], today: dt.date) -> bool:
        p = state["proposal"]
        if state["decision"] or not p:
            return False
        exp = _as_date(p.get("expires_on")) or (
            (_as_date(p.get("date")) or today) + dt.timedelta(days=self.expiry_days)
        )
        return today <= exp

    def propose(
        self,
        channel: str,
        job: str,
        item_id: str,
        proposal: str,
        recommendation: str,
        stake_usd: float,
        reviewer: str,
        *,
        today: dt.date | None = None,
    ) -> bool:
        """Append a proposal if not already decided or currently open. Returns True if appended."""
        day = today or dt.date.today()
        with self._locked():
            states = self._state(self.read_rows())
            existing = states.get(item_id)
            if existing and (existing["decision"] or self._is_open(existing, day)):
                return False
            self._append(
                [
                    {
                        "date": day.isoformat(),
                        "channel": channel,
                        "job": job,
                        "id": item_id,
                        "proposal": proposal,
                        "recommendation": recommendation,
                        "stake_usd": f"{stake_usd:.2f}",
                        "reviewer": reviewer,
                        "expires_on": (day + dt.timedelta(days=self.expiry_days)).isoformat(),
                        "decision": "",
                        "decided_on": "",
                    }
                ]
            )
            return True

    def decide(self, item_id: str, answer: str, *, today: dt.date | None = None) -> dict[str, Any]:
        """Record a reviewer's decision as an append-only row."""
        day = today or dt.date.today()
        with self._locked():
            states = self._state(self.read_rows())
            existing = states.get(item_id)
            if not existing or not existing["proposal"]:
                raise KeyError(f"Unknown decision id: {item_id}")
            row = dict(existing["proposal"])
            row["decision"] = answer.strip()
            row["decided_on"] = day.isoformat()
            self._append([row])
            return row

    def open_items(
        self,
        *,
        channel: str | None = None,
        reviewer: str | None = None,
        limit: int | None = None,
        today: dt.date | None = None,
    ) -> list[dict[str, str]]:
        day = today or dt.date.today()
        out = [s["proposal"] for s in self._state(self.read_rows()).values() if self._is_open(s, day)]
        if channel:
            out = [r for r in out if r.get("channel") == channel]
        if reviewer:
            out = [r for r in out if (r.get("reviewer") or "").strip().lower() == reviewer.lower()]
        out.sort(key=lambda r: (-_as_float(r.get("stake_usd")), r.get("date", ""), r["id"]))
        return out[:limit] if limit is not None else out

    def expired_items(self, *, today: dt.date | None = None) -> list[dict[str, str]]:
        day = today or dt.date.today()
        return [
            s["proposal"]
            for s in self._state(self.read_rows()).values()
            if s["proposal"] and not s["decision"] and not self._is_open(s, day)
        ]
