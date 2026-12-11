import datetime as dt
from pathlib import Path

import pytest

from growth_ops_engine.decision_log import DecisionLog
from growth_ops_engine.editorial_calendar import approved_rows
from growth_ops_engine.product_ready import check_product_ready
from growth_ops_engine.readonly_guard import WriteRefused, guard_request, register_secret, scrub
from growth_ops_engine.store import Store
from growth_ops_engine.transitions import TransitionError, apply


def test_readonly_guard_allows_reads_and_blocks_all_write_vectors():
    # Allowed reads
    guard_request("GET", "https://graph.facebook.com/v21.0/act_1/ads")
    guard_request("GET", "https://a.klaviyo.com/api/campaigns/")
    guard_request(
        "POST",
        "https://demo.myshopify.com/admin/api/2025-01/graphql.json",
        body={"query": 'query { products(first: 5) { edges { node { title } } } }'},
    )
    guard_request("POST", "https://analyticsdata.googleapis.com/v1beta/properties/1:runReport")
    guard_request("POST", "https://googleads.googleapis.com/v23/customers/1/googleAds:searchStream")
    guard_request("POST", "https://oauth2.googleapis.com/token", body={"grant_type": "refresh_token"})

    # Blocked writes & sneaky bypasses
    with pytest.raises(WriteRefused):
        guard_request("GET", "https://graph.facebook.com/v21.0/act_1/ads?method=post")
    with pytest.raises(WriteRefused):
        guard_request("GET", "https://graph.facebook.com/v21.0/act_1/ads", params={"batch": "[]"})
    with pytest.raises(WriteRefused):
        guard_request("POST", "https://a.klaviyo.com/api/campaign-send-jobs/")
    with pytest.raises(WriteRefused):
        guard_request(
            "POST",
            "https://demo.myshopify.com/admin/api/2025-01/graphql.json",
            body={"query": "# query comment\nmutation { productDelete(input: {}) { deletedProductId } }"},
        )
    with pytest.raises(WriteRefused):
        guard_request("DELETE", "https://demo.myshopify.com/admin/api/2025-01/products/1.json")


def test_secret_scrubber_masks_tokens():
    register_secret("super_secret_token_999")
    msg = scrub("Error calling https://api.example.com?access_token=abc123 with super_secret_token_999")
    assert "super_secret_token_999" not in msg
    assert "abc123" not in msg
    assert "[REDACTED]" in msg


def test_product_ready_fail_closed():
    base = {
        "handle": "ceramic-dripper",
        "status": "ACTIVE",
        "policy_cleared": True,
        "available_qty": 120,
        "daily_velocity": 4.0,
        "market_prices": {"US": 44.0},
        "url_status": 200,
    }
    ok = check_product_ready(base, "US", min_cover_days=21, restricted_tags=["rx-only"])
    assert ok.ready is True
    assert ok.cover_days == 30.0

    low_cover = check_product_ready({**base, "available_qty": 20}, "US", min_cover_days=21)
    assert low_cover.ready is False
    assert any("stock cover" in r for r in low_cover.reasons)

    unverified = check_product_ready({**base, "policy_cleared": False}, "US")
    assert unverified.ready is False


def test_decision_log_dedup_expiry_and_ranking(tmp_path: Path):
    log = DecisionLog(tmp_path / "decisions.csv", expiry_days=7)
    d1 = dt.date(2026, 9, 1)
    assert log.propose("creative", "fatigue", "id-1", "Low stake", "Keep", 500, "Lead", today=d1) is True
    assert log.propose("creative", "fatigue", "id-1", "Duplicate", "Keep", 500, "Lead", today=d1) is False
    assert log.propose("creative", "scale", "id-2", "High stake", "Scale", 3000, "Lead", today=d1) is True

    ranked = log.open_items(reviewer="Lead", today=d1)
    assert [r["id"] for r in ranked] == ["id-2", "id-1"]

    log.decide("id-2", "yes", today=d1)
    assert [r["id"] for r in log.open_items(reviewer="Lead", today=d1)] == ["id-1"]
    # Decided item cannot be re-proposed
    assert log.propose("creative", "scale", "id-2", "Repropose", "Scale", 3000, "Lead", today=d1) is False

    # Past 7-day expiry, id-1 drops off open_items and can be freshly re-proposed
    d_late = dt.date(2026, 9, 15)
    assert log.open_items(reviewer="Lead", today=d_late) == []
    assert len(log.expired_items(today=d_late)) == 1
    assert log.propose("creative", "fatigue", "id-1", "Still true", "Keep", 500, "Lead", today=d_late) is True


def test_editorial_calendar_reads_approved_rows_only(tmp_path: Path):
    cal = tmp_path / "2026-09.csv"
    cal.write_text(
        "date,channels,theme,route,job,format,product_handle,market,language,offer,status\n"
        "2026-09-21,paid ads,Fall Launch,R2,stop,ad,dripper,US,EN,,approved\n"
        "2026-09-22,paid ads,Unapproved Draft,R1,explain,ad,kettle,US,EN,,draft\n"
    )
    rows, note = approved_rows(tmp_path, "2026-09-20", "2026-09-25", channel="creative")
    assert len(rows) == 1
    assert rows[0]["theme"] == "Fall Launch"
    assert "1 approved" in note


def test_transitions_role_guard_and_idempotency():
    store = Store(":memory:")
    store.upsert_person("Lead", ["reviewer", "claims"])
    store.upsert_person("Junior", ["designer"])

    asset = store.create_item("asset", "submitted", {"file": "ad.png"}, market="US")
    claim = store.create_item("claim", "needs_person", {"text": "Bad claim"}, parent_id=asset["id"], market="US")

    # Wrong role blocked
    with pytest.raises(TransitionError, match="lacks required role"):
        apply(store, asset["id"], "approve", "Junior", "k-wrong-role")

    # Unresolved child claim blocks asset approval
    with pytest.raises(TransitionError, match="awaits claims sign-off"):
        apply(store, asset["id"], "approve", "Lead", "k-blocked")

    # Clear claim, then approve asset (twice with same action_key -> idempotent)
    apply(store, claim["id"], "clear", "Lead", "k-clear-1")
    a1 = apply(store, asset["id"], "approve", "Lead", "k-approve-1")
    a2 = apply(store, asset["id"], "approve", "Lead", "k-approve-1")
    assert a1["id"] == a2["id"]
    assert store.get_item(asset["id"])["state"] == "approved"
    store.close()
