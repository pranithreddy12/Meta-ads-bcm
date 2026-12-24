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
