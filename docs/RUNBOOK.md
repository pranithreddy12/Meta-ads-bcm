# Runbook

## Dead letters
A consumer that fails 5 times writes a row to `dead_letters` (error class only; the full
traceback is in the worker log). Fix the cause, then as the database admin, using the row's ids:

```sql
UPDATE event_deliveries SET status = 'pending', attempts = 0
 WHERE event_id = '<event_id>' AND consumer = '<consumer>';
DELETE FROM dead_letters WHERE event_id = '<event_id>' AND consumer = '<consumer>';
UPDATE outbox SET published_at = NULL WHERE id = '<event_id>';
```

## Migrations
Forward only. `python -m core.migrate` applies core and every product.

## Operator kill switches
With `DATABASE_URL_MIGRATOR` set. Clients cannot release these. The watchdog pauses every
campaign in each covered ad account at its next check (15 minutes), reads back, and emails you
if a pause is not confirmed. It never unpauses: after `off`, a person restarts campaigns.

```powershell
uv run python -m core.killswitch on "reason"
uv run python -m core.killswitch on "reason" product meta_ads
uv run python -m core.killswitch on "reason" account act_123
uv run python -m core.killswitch off "reason"
```
`off` releases only the same scope (add `product ...` or `account ...` to release those).

## Spend caps and the reserve
Each campaign's Meta cap is its lifetime spend plus its share of what the month still allows.
It is set again each month and when a campaign, budget or mandate changes; a failure keeps the
old cap and emails you. A reserve (`report_lag_hours`, `check_minutes` in `config/policy.yaml`
and `config/watchdog.yaml`) is held back, so a mandate needs, per 1 of daily budget, at least
1.8 daily, 14.1 weekly and 36.8 monthly.

## Rotate the vault key
Add a new id to `VAULT_KEYS`, point `VAULT_KEY_ID` at it, restart. Keep old ids: existing
tokens are decrypted with the key they were written with.

## A lead was not contacted
1. `webhook_events`: was it received? `outcome` shows why it failed (`unknown_page`,
   `not_connected`, an error class).
2. `messages.status`: `queued` (kill switch, or no legal name / contact_email), `suppressed`,
   `expired`, `failed`, `sending` (worker died mid-send: check the provider before resending),
   `simulated` (EMAIL_MODE is not smtp).
3. No message row: no consent ticked, no email, or a brain fact or niche pack is missing.

## Watchdog
Must be running whenever ads are. Each cycle (15 minutes) logs `checked N tenants`; no such
line for 30 minutes means it is down: restart it, and check spend in Ads Manager.
`watchdog check failed for tenant` or `could not pause` needs action now: pause in Ads Manager.
After a cap pause, only a person restarts the campaign; over cap it is paused again.

## AI and ads
- `this month's AI budget is used up`: raise `monthly_budget_usd` in `config/ai.yaml` or wait.
- A plan `failed` shows the reason on the plan; the worker log has the trace.
- Spend by tenant: `SELECT tenant_id, sum(coalesce(actual, reserved))/1e6 FROM llm_usage
  WHERE created_at >= date_trunc('month', now()) GROUP BY 1;`

## Launches

Set the mode (every install starts in shadow, which writes nothing):

    python -m apps.set_mode TENANT_ID supervised

`GET /tenants/{id}/meta-ads/launches` shows each launch, its Meta ids and any hand changes.

| Status | Meaning | What to do |
|---|---|---|
| requested | queued or retrying | wait; `error` says why it is waiting |
| live | switched on | nothing |
| blocked | the policy engine or a check said no | fix the reason, then request a new launch |
| mismatch | Meta differs from the plan | inspect the objects in Ads Manager before anything else |
| failed | three errors, or a fault on our side | fix it, then `POST .../launches/{id}/retry` |

A stopped launch can leave PAUSED objects in Ads Manager. They spend nothing. A new launch
makes new ones, so delete the old ones by hand.

## Supervised and autopilot

Start every new client in supervised mode for 14 days. Before switching to autopilot check:
tracking works, at least 10 leads were handled correctly, no ad rejections are open, and you have
read the decision log.

The owner approves or rejects changes on the dashboard (`GET/POST .../meta-ads/changes`).

| Change status | Meaning |
|---|---|
| pending | waiting for a click; dropped after 24 hours |
| approved | queued; applied within a minute |
| applied | done and read back from Meta |
| blocked | the policy engine said no; `error` says why |
| stale | someone changed the budget by hand first |
| failed | three Meta errors, or a fault on our side |

After three errors the account's write queue stops. Fix the cause, then run
`python -m apps.set_mode TENANT_ID MODE`, which restarts it.

## Alerts to the operator

Set `OPERATOR_EMAIL` and the SMTP settings on the API, worker and watchdog. Check delivery
with `python -m core.alerts`; it exits non-zero if nothing was sent. An alert is also logged
as `ALERT` when it cannot be emailed.

## Preflight, warm-up, health, rejected ads

A blocked launch or a refused `apps.set_mode` names each failed check as `preflight:<name>`.
A check with no answer fails. `test_lead` needs one Meta test lead whose follow-up was sent.
`apps.set_mode` needs `DATABASE_URL` as well as `DATABASE_URL_MIGRATOR`, and the vault keys.

A new ad account is read-only for 3 days (`warmup_days` in `config/policy.yaml`). The worker
checks token and account health daily, and looks for rejected ads every 15 minutes.

## Upgrading to the audit fixes

    uv run python -m core.migrate     # core_0006, meta_ads_0005 and 0006
    uv run python -m core.niche       # niche pack version 2: stable question keys
    uv run python -m apps.scrub       # removes anything secret already stored

Restart the API, worker and watchdog. `core_0006` or `meta_ads_0006` failing means a row
already points at another tenant's row: stop and investigate, do not delete it blindly.

## CRM feedback to Meta
The hourly `crm_events` job sends new lead stages to the dataset given to `apps.connect_meta`.
Connections made without one send nothing; run `connect_meta` again with the dataset id.
Set `META_TEST_EVENT_CODE` only while testing with Events Manager's Test Events tool.

## Operator console
`/operator` in the web app, for the user ids in `OPERATOR_USER_IDS`. The API and worker need
`DATABASE_URL_CONSOLE`. On a database created before phase 8, give the role a password once
after `python -m core.migrate`:

```sql
ALTER ROLE platform_console LOGIN PASSWORD '...';
```

## Deleting a business, and switching a product off
`/operator`, on the client's row. Delete asks for the business name, then whether you checked Ads
Manager; answer Cancel to have us pause the ads and delete only if Meta confirms. A product
switched off stops its jobs, not running ads; leads and events are still recorded. To stop the
ads: use "Stop one product or ad account".

## CRM events not arriving
Stages are held while Meta Ads is in shadow mode, during warm-up, while restricted or stopped.
They expire after seven days, with an alert except in shadow mode. Refused stages are
retried after the others.

## Letting a new client's ad account go live
Self-serve setup needs no code change, but live calls still need the account in
`META_LIVE_ALLOWED_AD_ACCOUNTS` (then restart the API, worker and watchdog).
