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

## Stop everything (platform-wide)
With `DATABASE_URL_MIGRATOR` set. Clients cannot release this switch.

```powershell
uv run python -m core.killswitch on "reason"
uv run python -m core.killswitch off "reason"
```
The policy engine checks switches on each write. Pauses are still allowed.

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
