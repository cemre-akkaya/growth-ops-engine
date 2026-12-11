"""Transactional, idempotent human-approval state machine.

Every human button click or CLI action goes through `apply()`:
  1. Checks the transition is legal for `(kind, state)` and the person's role.
  2. Runs structural guards (e.g., an asset cannot be approved while any child claim or
     localization check is unresolved).
  3. Records who, what, why, `ai_version`, and `human_version` in `approvals` alongside the
     state move in a single SQLite transaction.
  4. Deduplicates retries by `action_key`: the same click lands exactly once.
"""

from __future__ import annotations

import json
import sqlite3
from typing import Any

from .store import Store, new_id, now_iso

# kind -> state -> {action: (next_state, allowed_roles)}
MACHINES: dict[str, dict[str, dict[str, tuple[str, set[str]]]]] = {
    "card": {
        "proposed": {"pick": ("picked", {"picker"}), "not_now": ("not_now", {"picker"})},
    },
    "refresh": {
        "proposed": {"pick": ("picked", {"picker"}), "not_now": ("not_now", {"picker"})},
    },
    "brief": {
        "drafted": {"submit": ("in_review", {"brief_writer", "system"})},
        "in_review": {
            "approve": ("approved", {"brief_approver"}),
            "send_back": ("drafted", {"brief_approver"}),
        },
        "approved": {"to_board": ("on_board", {"system"})},
    },
    "claim": {
        "needs_person": {
            "clear": ("cleared", {"claims"}),
            "stop": ("stopped", {"claims"}),
            "rewrite": ("rewritten", {"claims"}),
        },
    },
    "localization": {
        "needs_check": {
            "approve": ("validated", {"localizer"}),
            "send_back": ("fix_requested", {"localizer"}),
        },
        "fix_requested": {"resubmit": ("needs_check", {"system", "brief_writer"})},
    },
    "asset": {
        "submitted": {
            "approve": ("approved", {"reviewer"}),
            "send_back": ("fix_requested", {"reviewer"}),
        },
        "fix_requested": {"resubmit": ("submitted", {"designer", "system"})},
        "approved": {"hand_off": ("handed_off", {"system"})},
        "handed_off": {
            "live": ("live", {"launcher"}),
            "rejected_by_platform": ("fix_requested", {"launcher"}),
        },
    },
    "test": {
        "proposed": {
            "approve": ("registered", {"test_approver"}),
            "reject": ("rejected", {"test_approver"}),
        },
    },
    "decision": {
        "open": {"answer": ("answered", {"owner"})},
    },
}


class TransitionError(RuntimeError):
    pass


def _children_clear_guard(store: Store, item: dict[str, Any]) -> list[str]:
    blockers: list[str] = []
    for c in store.items(kind="claim", parent_id=item["id"]):
        if c["state"] == "needs_person":
            blockers.append(f"claim {c['id']} awaits claims sign-off")
        elif c["state"] == "stopped":
            blockers.append(f"claim {c['id']} was stopped")
    for loc in store.items(kind="localization", parent_id=item["id"]):
        if loc["state"] != "validated":
            blockers.append(f"localization {loc['id']} is {loc['state']}, not validated")
    return sorted(set(blockers))


GUARDS = {("asset", "approve"): _children_clear_guard}


def person_roles(store: Store, person: str) -> set[str]:
    if person == "system":
        return {"system"}
    row = store.one("SELECT roles FROM people WHERE name = ?", (person,))
    if not row:
        raise TransitionError(f"'{person}' is not a registered person")
    return set(json.loads(row["roles"]))


def allowed_actions(kind: str, state: str) -> list[str]:
    return list(MACHINES.get(kind, {}).get(state, {}).keys())


def apply(
    store: Store,
    item_id: str,
    action: str,
    person: str,
    action_key: str,
    *,
    note: str | None = None,
    reason_code: str | None = None,
    ai_version: str | None = None,
    human_version: str | None = None,
) -> dict[str, Any]:
    """Execute one state transition with role, guard, and idempotency checks."""
    existing = store.one("SELECT * FROM approvals WHERE action_key = ?", (action_key,))
    if existing:
        return existing

    item = store.get_item(item_id)
    if not item:
        raise TransitionError(f"Unknown item '{item_id}'")

    spec = MACHINES.get(item["kind"], {}).get(item["state"], {}).get(action)
    if not spec:
        raise TransitionError(
            f"Action '{action}' is not allowed for {item['kind']} in state '{item['state']}'"
        )
    next_state, required_roles = spec
    roles = person_roles(store, person)
    if not (roles & required_roles):
        raise TransitionError(
            f"'{person}' lacks required role {sorted(required_roles)} for {item['kind']}.{action}"
        )

    guard = GUARDS.get((item["kind"], action))
    if guard:
        blockers = guard(store, item)
        if blockers:
            raise TransitionError("Blocked: " + "; ".join(blockers))

    data = json.loads(item["data"])
    ai_text = ai_version if ai_version is not None else data.get("text")
    ts = now_iso()
    approval_id = new_id("apr")
    try:
        with store.conn:
            store.conn.execute(
                "INSERT INTO approvals "
                "(id, item_id, action, from_state, to_state, person, action_key, reason_code, note, ai_version, human_version, at) "
                "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                (
                    approval_id,
                    item_id,
                    action,
                    item["state"],
                    next_state,
                    person,
                    action_key,
                    reason_code,
                    note,
                    ai_text,
                    human_version,
                    ts,
                ),
            )
            store.conn.execute(
                "UPDATE items SET state = ?, updated_at = ? WHERE id = ?",
                (next_state, ts, item_id),
            )
    except sqlite3.IntegrityError:
        row = store.one("SELECT * FROM approvals WHERE action_key = ?", (action_key,))
        if row:
            return row
        raise
    return store.one("SELECT * FROM approvals WHERE id = ?", (approval_id,))  # type: ignore[return-value]
