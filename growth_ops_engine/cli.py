#!/usr/bin/env python3
"""CLI for growth-ops-engine — includes a zero-credential end-to-end offline demo."""

from __future__ import annotations

import argparse
import datetime as dt
import pathlib
import sys
import tempfile

import yaml

from growth_ops_engine.decision_log import DecisionLog
from growth_ops_engine.evals.checks import differs_from_rejected, no_banned_claims
from growth_ops_engine.evals.rejections_to_cases import compile_cases
from growth_ops_engine.product_ready import check_product_ready
from growth_ops_engine.readonly_guard import WriteRefused, guard_request
from growth_ops_engine.store import Store
from growth_ops_engine.transitions import TransitionError, apply


def run_demo() -> int:
    print("== 1. Structural Read-Only Guard ==")
    guard_request("GET", "https://graph.facebook.com/v21.0/act_123/ads")
    print("  ALLOWED: GET Meta Graph ads")
    try:
        guard_request("GET", "https://graph.facebook.com/v21.0/act_123/ads?method=post")
    except WriteRefused as exc:
        print(f"  BLOCKED: {exc}")
    try:
        guard_request(
            "POST",
            "https://demo.myshopify.com/admin/api/2025-01/graphql.json",
            body={"query": "mutation { productUpdate(input: {}) { userErrors { message } } }"},
        )
    except WriteRefused as exc:
        print(f"  BLOCKED: {exc}")

    print("\n== 2. Fail-Closed Product Readiness Gate ==")
    low_stock = check_product_ready(
        {
            "handle": "ceramic-pour-over",
            "status": "ACTIVE",
            "policy_cleared": True,
            "available_qty": 40,
            "daily_velocity": 5.0,
            "market_prices": {"US": 48.0},
            "url_status": 200,
        },
        market="US",
        min_cover_days=21,
    )
    print(f"  {low_stock.handle}: ready={low_stock.ready}, reasons={low_stock.reasons}")

    print("\n== 3. File-Locked Expiring Decision Log ==")
    with tempfile.TemporaryDirectory() as tmp:
        log = DecisionLog(pathlib.Path(tmp) / "decisions.csv")
        today = dt.date(2026, 9, 20)
        log.propose("creative", "fatigue_and_refresh", "ref-01", "Refresh tired hero hook", "Pick variant A", 4500.0, "Lead", today=today)
        log.propose("social", "social_radar", "soc-01", "Approve weekly thread", "Ship", 600.0, "Lead", today=today)
        ranked = log.open_items(reviewer="Lead", today=today)
        print(f"  Ranked open items (highest $ stake first): {[r['id'] for r in ranked]}")

        print("\n== 4. Human-Approval State Machine + Child-Blocker Guard ==")
        store = Store(pathlib.Path(tmp) / "engine.db")
        store.upsert_person("Lead", ["picker", "claims", "reviewer"])
        asset = store.create_item("asset", "submitted", {"title": "US_EN_R2_craft_916_v1.png"}, market="US")
        claim = store.create_item("claim", "needs_person", {"text": "Clinically proven to cure insomnia"}, parent_id=asset["id"], market="US")
        try:
            apply(store, asset["id"], "approve", "Lead", "click-asset-1")
        except TransitionError as exc:
            print(f"  ASSET GUARD BLOCKED: {exc}")

        apply(
            store,
            claim["id"],
            "rewrite",
            "Lead",
            "click-claim-1",
            reason_code="PROHIBITED_CLAIM",
            note="Remove disease claim and superlative",
            human_version="Built for calmer evening routines.",
        )
        print("  CLAIM REWRITTEN -> compiling rejection into Promptfoo regression case...")

        cases = compile_cases(store, limit=10)
        print(f"  Compiled {len(cases)} regression case(s):")
        print("  " + yaml.safe_dump(cases[0], sort_keys=False).replace("\n", "\n  ").strip())

        ctx = {"vars": cases[0]["vars"]}
        bad_res = no_banned_claims({"rewrite": "Clinically proven to cure insomnia"}, ctx)
        good_res = no_banned_claims({"rewrite": "Designed for slower evening routines."}, ctx)
        diff_res = differs_from_rejected({"rewrite": "Designed for slower evening routines."}, ctx)
        print("\n== 5. Offline Eval Gate Check ==")
        print(f"  Old copy check:  pass={bad_res['pass']} ({bad_res['reason']})")
        print(f"  New copy check:  pass={good_res['pass']} ({good_res['reason']})")
        print(f"  Differs check:   pass={diff_res['pass']} ({diff_res['reason']})")
        store.close()
    return 0


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description="growth-ops-engine CLI")
    sub = ap.add_subparsers(dest="cmd")
    sub.add_parser("demo", help="Run zero-credential offline end-to-end demonstration")
    args = ap.parse_args(argv)
    if args.cmd == "demo":
        return run_demo()
    ap.print_help()
    return 0


if __name__ == "__main__":
    sys.exit(main())
