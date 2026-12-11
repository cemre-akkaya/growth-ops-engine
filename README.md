# growth-ops-engine

Most growth and marketing AI agents fail in production for boring operational reasons, not model intelligence: an agent accidentally hits a write endpoint, proposes an ad for a SKU with 4 days of stock left, spams an executive with 30 stale decisions, or repeats the exact copy mistake a reviewer rejected last Tuesday.

`growth-ops-engine` is the safety, state-machine, and regression-eval core for read-only agentic growth workflows — runnable offline in seconds with zero API keys.

## Try the end-to-end demo in 30 seconds (no credentials required)

```bash
pip install -e ".[dev]"
growth-engine demo
```

The demo runs all five subsystems locally on an ephemeral SQLite database:
1. Blocks a sneaky `GET ...?method=post` Meta Graph write override and a Shopify GraphQL `mutation`.
2. Fails closed on a SKU with 8 days of stock cover (< 21-day minimum).
3. Ranks cross-channel proposals in a file-locked, 7-day expiring decision log by weekly dollars at stake.
4. Blocks approving an asset while its child claims check is unresolved, then records a human rewrite.
5. Compiles that human rejection into a Nunjucks-safe Promptfoo regression test case and runs offline eval checks.

## Five non-obvious design decisions

### 1. Structural read-only guard (`readonly_guard.py`)
"Please don't mutate live accounts" in a prompt is not a safety boundary. `guard_request()` refuses writes in code before any request leaves:
- **Meta Graph:** GET only, and blocks `method=`, `_method=`, and `batch=` parameters (Meta treats `GET?method=post` as a write).
- **Shopify Admin:** GET, or POST to `graphql.json` *only* after stripping comments and string literals and verifying the document is a pure `query` (never `mutation` or `subscription`).
- **Klaviyo (`*.klaviyo.com`):** GET only — a POST can trigger a live campaign send.
- **Secret scrubbing:** `scrub()` masks registered tokens and `Bearer`/`access_token` query params in errors and logs.

### 2. Append-only, file-locked decision log with 7-day expiry (`decision_log.py`)
Parallel scheduled agent runs share one append-only CSV guarded by `fcntl.flock`. Proposals expire automatically after 7 days so stale unapproved items are never shipped late, and open items sort by weekly `stake_usd` so the executive digest stays capped.

### 3. Fail-closed product readiness (`product_ready.py`)
Before any ad, email, or social job features a SKU, `check_product_ready()` checks five conditions: policy clearance, `ACTIVE` status, `>= 21` days of stock cover, valid market price, and HTTP 200 landing URL. Missing data fails closed (`ready=False`) with explicit reasons.

### 4. Idempotent approval state machine with child blockers (`transitions.py` + `store.py`)
Every Slack click or CLI action passes through `apply(store, item_id, action, person, action_key)`:
- Enforces declarative state transitions and per-role permissions.
- Deduplicates double-clicks or webhook retries by `action_key`.
- Child-blocker guards prevent approving an asset while any child `claim` or `localization` item is still open or stopped.
- Records `ai_version`, `human_version`, `reason_code`, and `note` in one transaction.

### 5. Rejections -> Promptfoo regression cases (`evals/rejections_to_cases.py` + `evals/checks.py`)
Every human `stop`, `rewrite`, or `send_back` in the `approvals` table compiles directly into a Promptfoo regression case (`rejections-to-cases --db var/engine.db`).
- **Template-injection defense:** Promptfoo renders vars/assertions via Nunjucks, and `{% raw %}` can be escaped by `{%- endraw -%}` inside untrusted text. `neutralise()` breaks every `{` opener (`{%`, `{{`, `{#`) with a zero-width space (`\u200b`), and `checks.py` strips `\u200b` when checking `differs_from_rejected`.
- **Copy-field-only screening:** `no_banned_claims` inspects only customer-facing copy fields so a brief's `do_not_say` warning list never triggers false positives.

## Non-goals

- **Not a live ad-platform publisher.** Nothing here pauses, uploads, launches, or sends campaigns — a human or separate audited executor does that.
- **No hardcoded brand rules or margin formulas.** Example thresholds live in [`config.example.yaml`](config.example.yaml) with invented values.
- **No built-in LLM SDK dependency.** Plug any model provider into the Promptfoo harness or agent runners.

MIT License.
