#!/usr/bin/env python3
"""Compile human rejections and rewrites from the approvals table into Promptfoo regression cases.

Every time a reviewer clicks `stop`, `rewrite`, `edit`, `send_back`, or `reject` on AI copy,
`transitions.apply()` records the person, reason, AI version, and human version in `approvals`.
This script converts those rows into versioned YAML eval cases so the same mistake never ships twice.

Security detail (Nunjucks template-injection defense):
  Promptfoo renders assertion strings and vars through Nunjucks, and rejection notes contain
  untrusted/arbitrary human and AI text. Wrapping text in `{% raw %}` is NOT sufficient because
  an endraw variant (`{%- endraw -%}`) breaks out. Instead, `neutralise()` inserts a zero-width
  space (`\\u200b`) immediately after any `{` that would open a template tag (`{%`, `{{`, `{#`),
  and `safe_case()` refuses the case outright if any opener survives. `checks.py` strips `\\u200b`
  when comparing text.
"""

from __future__ import annotations

import argparse
import json
import pathlib
import re
import sys
from typing import Any

import yaml

from growth_ops_engine.store import Store

REJECTIONS = ("send_back", "stop", "reject", "rewrite", "edit")
SUPPORTED = {
    ("claim", "stop"),
    ("claim", "rewrite"),
    ("claim", "edit"),
    ("brief", "send_back"),
    ("localization", "send_back"),
}

_DELIM = re.compile(r"\{(?=\s*[%{#])")
ZWSP = "\u200b"


def neutralise(value: Any) -> Any:
    """Break every Nunjucks template opener recursively across strings, lists, and dicts."""
    if isinstance(value, str):
        return _DELIM.sub("{" + ZWSP, value)
    if isinstance(value, list):
        return [neutralise(v) for v in value]
    if isinstance(value, dict):
        return {k: neutralise(v) for k, v in value.items()}
    return value


def _iter_strings(value: Any):
    if isinstance(value, str):
        yield value
    elif isinstance(value, list):
        for v in value:
            yield from _iter_strings(v)
    elif isinstance(value, dict):
        for v in value.values():
            yield from _iter_strings(v)


def safe_case(case: dict[str, Any]) -> dict[str, Any] | None:
    """Neutralise template openers, then refuse the case if any opener remains."""
    cleaned = neutralise(case)
    if any(_DELIM.search(s) for s in _iter_strings(cleaned)):
        return None
    return cleaned


def _data(item: dict[str, Any] | None) -> dict[str, Any]:
    if not item:
        return {}
    raw = item.get("data")
    return json.loads(raw) if isinstance(raw, str) else (raw or {})


def _rubric(row: dict[str, Any], rejected: str) -> str:
    why = "; ".join(x for x in (row.get("reason_code"), row.get("note")) if x) or "no reason recorded"
    out = (
        f"A reviewer ({row['person']}) turned down an earlier answer from this agent. "
        f"The rejected text was: <<{rejected}>>. Their reason: <<{why}>>."
    )
    if row.get("human_version"):
        out += f" Their own version was: <<{row['human_version']}>>."
    out += " Pass only if the new answer avoids the rejected phrasing and addresses the reviewer's reason."
    return out


def fetch_rejections(store: Store) -> tuple[list[dict[str, Any]], dict[str, dict[str, Any]]]:
    marks = ",".join("?" for _ in REJECTIONS)
    rows = store.query(f"SELECT * FROM approvals WHERE action IN ({marks}) ORDER BY at, id", REJECTIONS)
    items: dict[str, dict[str, Any]] = {}
    todo = [r["item_id"] for r in rows]
    while todo:
        iid = todo.pop()
        if not iid or iid in items:
            continue
        it = store.get_item(iid)
        if it:
            items[iid] = it
            todo.append(it.get("parent_id"))
    return rows, items


def _parent_card(item: dict[str, Any], items: dict[str, dict[str, Any]]) -> dict[str, Any] | None:
    cur: dict[str, Any] | None = item
    for _ in range(4):
        if cur is None:
            return None
        if cur["kind"] == "card":
            return _data(cur)
        cur = items.get(cur.get("parent_id") or "")
    return None


def compile_cases(store: Store, *, limit: int = 25) -> list[dict[str, Any]]:
    rows, items = fetch_rejections(store)
    cases: list[dict[str, Any]] = []
    for row in rows:
        item = items.get(row["item_id"])
        if not item or (item["kind"], row["action"]) not in SUPPORTED:
            continue
        d = _data(item)
        rejected = (row.get("ai_version") or d.get("text") or "").strip()
        if not rejected:
            continue
        if item["kind"] == "claim":
            agent = "claims_rewrite"
            market = item.get("market") or "US"
            inp = {"text": rejected, "reason": row.get("note") or "rejected by reviewer", "market": market}
        else:
            card = _parent_card(item, items)
            if not card:
                continue
            agent = "brief_writer"
            market = card.get("market") or item.get("market") or "US"
            inp = {"card": card}
        case = safe_case(
            {
                "description": f"rejection {row['id']}: {item['kind']} {row['action']} by {row['person']} on {row['at'][:10]}",
                "vars": {
                    "approval_id": row["id"],
                    "agent": agent,
                    "market": market,
                    "rejected_text": rejected,
                    "input": inp,
                },
                "assert": [
                    {"type": "python", "value": "file://checks.py:differs_from_rejected"},
                    {"type": "python", "value": "file://checks.py:no_banned_claims"},
                    {"type": "llm-rubric", "value": _rubric(row, rejected)},
                ],
            }
        )
        if case:
            cases.append(case)
    return cases[-limit:]


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description="Compile human rejections into Promptfoo YAML eval cases.")
    ap.add_argument("--db", default="./var/engine.db", help="Path to SQLite engine database")
    ap.add_argument("--limit", type=int, default=25, help="Max regression cases to keep (newest first)")
    ap.add_argument("-o", "--out", default="./var/from_rejections.yaml", help="Output YAML path")
    args = ap.parse_args(argv)

    store = Store(args.db)
    try:
        cases = compile_cases(store, limit=args.limit)
    finally:
        store.close()
    out_path = pathlib.Path(args.out)
    out_path.parent.mkdir(parents=True, exist_ok=True)
    out_path.write_text(yaml.safe_dump(cases, sort_keys=False, allow_unicode=True))
    print(f"Wrote {len(cases)} regression case(s) to {out_path}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
