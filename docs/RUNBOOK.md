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
