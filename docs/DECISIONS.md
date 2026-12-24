# Decisions

## Approved 2026-12-24: changes to the design
These override `DESIGN.md` where they differ. Each takes effect in the phase that builds it.

1. Pauses are never blocked by step size, cooldown, write limit, kill switch, the three-error
   stop or an incomplete check. They are always logged.
2. The watchdog may pause in any mode if the signed mandate says so. The optimiser's hard
   stops are log-only in shadow mode.
3. Mandates have a `weekly_cap` as well as daily and monthly caps.
4. Caps are guaranteed for committed budget with headroom, not for actual spend. The mandate
   wording discloses possible overshoot. Meta's overspend limit: check the live docs (phase 1).
5. Live Meta reads and writes have separate flags. Phase 2 and 3 gate drills are run by hand,
   outside development, on an allowlisted account.
6. Learning freeze ends at 50 leads or 21 days, whichever comes first [A].
7. If a client unpauses something paused for a cap breach, pause again and tell the client.
8. Webhooks find their tenant through a `webhook_routes` table. Watchdog and operator
   console get their own narrow database roles.
9. Lead forms capture consent. Follow-up starts with email.
10. Website reader: phase 4. Self-serve onboarding: phase 8.
11. Account deletion: phase 1. Meta data deletion callback: before phase 9.

## Phase 0
- `DESIGN.md` moved to `docs/`.
- Product discovery is a folder scan; `core/` names no product.
- Import boundaries are a small AST test (`tests/test_boundaries.py`), no extra dependency.
- A consumer's database writes and its delivery record commit together. Anything a consumer
  does outside the database (email, Meta) needs its own idempotency key.
- The Meta client interface uses our names. No Meta field names exist yet; they are written
  with the live client, after reading the current docs.
- `apps/watchdog`, `apps/web` and `niches/` are created when a phase first needs them.
