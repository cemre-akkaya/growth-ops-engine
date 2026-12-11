"""Structural read-only HTTP/GraphQL guard and token scrubber.

Refuses any outgoing request that could mutate a live commerce, ads, analytics, or ESP account
*before* the request leaves the process:
  - Meta Graph API: GET only, and rejects `method=` / `_method=` / `batch=` overrides in URL,
    query params, or body (Graph treats GET?method=post as a write).
  - Shopify Admin API: GET, or POST to `graphql.json` ONLY when the stripped GraphQL document is
    a pure `query` (comments and string literals stripped first; any `mutation` or `subscription`
    is refused).
  - GA4 Data API: POST only to `:runReport`.
  - Google Ads API: POST only to `:search` or `:searchStream`.
  - Klaviyo (`*.klaviyo.com`): GET only (POST can trigger a live campaign send).
  - OAuth token refresh: POST only to `oauth2.googleapis.com/token` with `grant_type=refresh_token`.
  - Every other POST / PUT / PATCH / DELETE: refused.
"""

from __future__ import annotations

import json
import re
import urllib.parse
from typing import Any

_SECRETS: set[str] = set()


class WriteRefused(RuntimeError):
    """Raised before any request leaves when it could mutate a live system."""


def register_secret(value: str | None) -> str | None:
    if value and len(value) >= 6:
        _SECRETS.add(value)
    return value


def scrub(text: str) -> str:
    """Mask every registered secret plus common Bearer/access_token URL patterns."""
    out = str(text)
    for sec in sorted(_SECRETS, key=len, reverse=True):
        out = out.replace(sec, "[REDACTED]")
    out = re.sub(r"(access_token|api_key|token|secret)=([^&\s]+)", r"\1=[REDACTED]", out, flags=re.I)
    out = re.sub(r"(Bearer\s+)[^\s\"']+", r"\1[REDACTED]", out, flags=re.I)
    return out


def _strip_graphql_noise(query: str) -> str:
    """Strip GraphQL comments (# ...) and string literals so mutation detection cannot be bypassed."""
    no_blocks = re.sub(r'"""[\s\S]*?"""', '""', query)
    no_strings = re.sub(r'"(?:\\.|[^"\\])*"', '""', no_blocks)
    no_comments = re.sub(r"#[^\n]*", "", no_strings)
    return no_comments.strip()


def assert_readonly_graphql(query: str) -> None:
    cleaned = _strip_graphql_noise(query)
    if not cleaned:
        raise WriteRefused("Empty GraphQL document refused")
    if re.search(r"\b(mutation|subscription)\b", cleaned, flags=re.IGNORECASE):
        raise WriteRefused("GraphQL mutation/subscription refused by read-only guard")
    if not (cleaned.startswith("{") or re.match(r"^query\b", cleaned, flags=re.IGNORECASE)):
        raise WriteRefused("Only explicit or shorthand GraphQL queries are allowed")


def guard_request(
    method: str,
    url: str,
    *,
    params: dict[str, Any] | None = None,
    body: dict[str, Any] | str | bytes | None = None,
) -> None:
    """Validate an outgoing HTTP call and raise WriteRefused if it could mutate a live account."""
    verb = method.upper().strip()
    parsed = urllib.parse.urlparse(url)
    host = (parsed.hostname or "").lower()
    path = parsed.path or ""

    qs = urllib.parse.parse_qs(parsed.query)
    merged_keys = {k.lower() for k in qs}
    if params:
        merged_keys |= {str(k).lower() for k in params}
    if isinstance(body, dict):
        merged_keys |= {str(k).lower() for k in body}

    # Meta Graph treats GET?method=post or batch= as writes.
    if "graph.facebook.com" in host:
        if verb != "GET":
            raise WriteRefused(f"Meta Graph {verb} refused (GET only)")
        for forbidden in ("method", "_method", "batch"):
            if forbidden in merged_keys:
                raise WriteRefused(f"Meta Graph param '{forbidden}' refused (write override)")
        return

    # Klaviyo: GET only; POST can launch sends or mutate lists.
    if host == "klaviyo.com" or host.endswith(".klaviyo.com"):
        if verb != "GET":
            raise WriteRefused(f"Klaviyo {verb} refused (GET only)")
        return

    if verb == "GET":
        return

    # Allowlisted read-only POST endpoints only.
    if verb == "POST":
        if host.endswith(".myshopify.com") and path.endswith("/graphql.json"):
            payload = body
            if isinstance(payload, (bytes, bytearray)):
                payload = payload.decode("utf-8", errors="replace")
            if isinstance(payload, str):
                try:
                    payload = json.loads(payload)
                except json.JSONDecodeError as exc:
                    raise WriteRefused("Unparseable Shopify GraphQL body refused") from exc
            if not isinstance(payload, dict) or not isinstance(payload.get("query"), str):
                raise WriteRefused("Shopify GraphQL POST missing string 'query'")
            assert_readonly_graphql(payload["query"])
            return

        if "analyticsdata.googleapis.com" in host and path.endswith(":runReport"):
            return

        if "googleads.googleapis.com" in host and (
            path.endswith(":search") or path.endswith(":searchStream")
        ):
            return

        if host == "oauth2.googleapis.com" and path == "/token":
            grant = None
            if isinstance(body, dict):
                grant = body.get("grant_type")
            elif isinstance(body, str):
                grant = (urllib.parse.parse_qs(body).get("grant_type") or [None])[0]
            if grant == "refresh_token":
                return
            raise WriteRefused("OAuth token POST allowed only for grant_type=refresh_token")

    raise WriteRefused(f"{verb} {host}{path} refused by structural read-only guard")
