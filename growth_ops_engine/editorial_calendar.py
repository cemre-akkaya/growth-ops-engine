"""Approved-only monthly editorial calendar reader (`calendar/<YYYY-MM>.csv`).

Every channel job (paid creative, social, email) reads only rows marked `status=approved`.
Draft rows are counted and surfaced in the status note, never silently promoted.
"""

from __future__ import annotations

import csv
import datetime as dt
import pathlib

COLS = [
    "date",
    "channels",
    "theme",
    "route",
    "job",
    "format",
    "product_handle",
    "market",
    "language",
    "offer",
    "status",
]
CHANNEL_ALIASES = {
    "creative": {"creative", "ad", "ads", "meta", "paid", "paid ads", "tiktok ads"},
    "social": {"social", "instagram", "ig", "tiktok", "organic"},
    "email": {"email", "esp", "newsletter", "sms"},
}


def _d(value: str | dt.date) -> dt.date | None:
    if isinstance(value, dt.date):
        return value
    try:
        return dt.date.fromisoformat(str(value).strip()[:10])
    except ValueError:
        return None


def month_files(cal_dir: pathlib.Path, start: dt.date, end: dt.date) -> list[pathlib.Path]:
    out, cur = [], start.replace(day=1)
    while cur <= end:
        out.append(cal_dir / f"{cur:%Y-%m}.csv")
        cur = (cur.replace(day=28) + dt.timedelta(days=4)).replace(day=1)
    return out


def _matches_channel(row: dict[str, str], channel: str | None) -> bool:
    if not channel:
        return True
    raw = (row.get("channels") or "").replace(";", ",").replace("+", ",").replace("/", ",")
    words = {w.strip().lower() for w in raw.split(",") if w.strip()}
    return "all" in words or bool(words & CHANNEL_ALIASES.get(channel, {channel.lower()}))


def approved_rows(
    cal_dir: pathlib.Path | str,
    start: str | dt.date,
    end: str | dt.date,
    *,
    channel: str | None = None,
) -> tuple[list[dict[str, str]], str]:
    s, e = _d(start), _d(end)
    if not s or not e:
        raise ValueError("start and end must be ISO dates")
    base = pathlib.Path(cal_dir)
    files = [p for p in month_files(base, s, e) if p.is_file()]
    if not files:
        return [], f"no approved calendar yet in {base}"
    rows: list[dict[str, str]] = []
    drafts = 0
    for p in files:
        with open(p, newline="", encoding="utf-8") as fh:
            for raw in csv.DictReader(fh):
                r = {k: (raw.get(k) or "").strip() for k in COLS}
                r["_file"] = p.name
                day = _d(r["date"])
                if not day or not (s <= day <= e) or not _matches_channel(r, channel):
                    continue
                if r["status"].lower() != "approved":
                    drafts += 1
                    continue
                rows.append(r)
    rows.sort(key=lambda r: (0 if r["format"].lower() == "ad" else 1, r["date"]))
    if not rows:
        if drafts:
            return [], f"no approved rows for {s}..{e} ({drafts} draft row(s) waiting for sign-off)"
        return [], f"no rows for {s}..{e}"
    return rows, f"{len(rows)} approved row(s) for {s}..{e}"
