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

## The server
One Linux server with Docker, 4 GB of memory or more [A], ports 80 and 443 open, and a domain name that
points at it. Everything restarts by itself after a crash or a reboot.

    cp .env.example .env && chmod 600 .env    # fill it in, the production part at the end too
    docker compose -f docker-compose.prod.yml up -d --build
    docker compose -f docker-compose.prod.yml ps
    docker compose -f docker-compose.prod.yml exec worker python -m core.alerts   # a test email

`migrate` runs first and stops: that is normal. In Clerk, allow `https://<DOMAIN>`. At Meta, use
`https://<DOMAIN>/webhooks/meta`. Reel Studio on the same server: `REEL_URL=http://host.docker.internal:<port>`.

**Upgrade:** make a backup (below), `git pull`, then `up -d --build` again. It migrates by itself.
Database changes only add, so the version before still runs on the newer database.

**Commands** in this file written `uv run python -m X` are
`docker compose -f docker-compose.prod.yml run --rm migrate python -m X` here. One that also needs
`DATABASE_URL` or the vault keys (`apps.set_mode`) runs in `worker`, given the migrator's address:
`exec -e DATABASE_URL_MIGRATOR=postgresql+asyncpg://postgres:<password>@postgres:5432/platform worker ...`.

## Backups
Once a day the database and the files go to `BACKUP_TO`, off the server. Dumps also stay on the
server for 14 days. `BACKUP FAILED` in `logs backup` means it is trying again each hour. Set
`BACKUP_PING_URL` so an outside monitor emails you when none arrives. The vault keys are not in
it: keep a copy of them somewhere else, or every client has to connect Facebook again. Backups hold
leads' details. Let the storage delete `db/` and `files-removed/` after 30 days or so, never `files/`.

    docker compose -f docker-compose.prod.yml exec backup sh /backup.sh once     # one now

**Restore drill**, before the first client and after big changes. It touches nothing live:

    docker compose -f docker-compose.prod.yml exec backup sh -c 'createdb drill && \
      pg_restore -d drill "$(ls /backups/*.dump | tail -1)" && \
      psql -d drill -c "SELECT count(*) FROM tenants" && dropdb drill'

For real, on a new server: start only `postgres` and `storage`, restore into `platform` with
`pg_restore --clean --if-exists -d platform`, copy `files/` back into the `files` volume with
`storage` stopped, put the same `.env` back, then start everything.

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

## The business was not told of a lead
The `tell_new_leads` job runs every minute over leads stored in the last 7 days, and records
`lead.told` in the audit log only when a mail server took the email. After a day you are told too. Check
the client's `contact_email` and the SMTP settings.

## "Stop rule reached" and "Claude keeps failing"
The stop rule comes from the client's Business settings and is told once: the ads still run, so look,
and pause if you agree. Changing either number starts a new count. Claude failing three times in a
row emails you once a day with the last reason; `brain_turns.error` has them all.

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

Set `OPERATOR_EMAIL` and the SMTP settings on the API, worker and watchdog. With
`META_LIVE_READ=1` the API and worker will not start without them; the watchdog starts and logs
an error. A client notice not sent within a day comes to you instead. Check delivery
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

## Upgrading to the Growth Brain

    uv run python -m core.migrate     # core_0011 and 0012, meta_ads_0012 to 0017

Restart the API and worker. The next insights sync reads 470 days of account totals, once.

## Web research
`monthly_searches: 0` in `config/ai.yaml` turns it off for everyone; restart the worker. After the
first live search, compare `input_tokens` in `llm_usage` with `tokens_per_search` and correct it.
A request stuck on "Looking now" for an hour has crashed: the client can ask again.

## Monthly plan
Made once a month for each client with `AI_MODE=live`, their numbers filled in and limits in date.
When one fails, the reason is on their Strategy page and "the answer broke our rules" details are in
the worker log as `strategy.plan refused`. They can ask again; each try uses their AI budget.

## Weekly recommendations
Made once a week for each client whose account was read in the last day, unless something is
paused. On a real account they change nothing: to see them, open the client's Recommendations
page. On a simulated account they follow the client's mode, through the `act` job (every minute);
the API needs `META_SIMULATOR=1` for its Approve button. New ads that stopped are in `ad_additions`
with the reason, and "Pause everything" stops them like anything else. With `AI_MODE`
off the figures are still worked out and the page says AI is off. Refused answers are in the
worker log as `advise.week refused`.

## Tests and results
The `results` job (every six hours) starts and ends tests and compares advice with what came of it.
It waits until the account was read that day. A result nobody can explain is stored in
`recommendations.result`, a test in `experiments`. Thresholds are under `learn` in
`config/growth.yaml`. Changes applied before `meta_ads_0017` have no time on them and are not judged.

**Rounds.** The daily `rounds` job copies the running ad with the cheapest leads and changes only
its opening or its headline, in turn. The owner approves the words on the recommendations page,
then the two run as a test. A new offer is the "Change the offer" recommendation with "Test it
first". No round starts while new ads or a test are under way, within 14 days of the last new
ads, before the first weekly look, or when the budget could not show a difference: half of 28
days' budget must pay for 20 leads at the target price. The log says why (`no new round`).
`ads.round` is one model call. Video views (`video_view`) and reading post reactions are
unverified against real Meta. `count_posts` reads them every six hours.

## Proof report (Growth Brain, step 8)
Two tests, one report. Answers and results are kept in `proof/proof.db` (not in git).

    # Made-up advisers, free. Each part needs a disposable Postgres server of its own.
    PROOF_ADVISER=rules PROOF_PART=1/10 uv run pytest tests/test_proof.py -k each_client
    PROOF_ADVISER=best PROOF_PART=1/10 uv run pytest tests/test_proof.py -k each_account
    uv run python -m simulator.proof best

    # Claude. THIS COSTS MONEY: only after the owner says yes to the amount.
    PROOF_ADVISER=model PROOF_MAX_USD=1 PROOF_PART=1/20 uv run pytest tests/test_proof.py -k each_account
    uv run python -m simulator.proof model

- Run the paid part in a terminal of your own, signed in to your own Anthropic Console account. A
  shell inside Claude Code has that app's own `ANTHROPIC_AUTH_TOKEN` set, and the run would use it.
- `PROOF_MAX_USD` is a total for everything in `proof.db`, not for one run, and never more than 30.
  A question that could pass it is not asked, and the test stops there. Unanswered questions count
  at their worst price. Deleting `proof.db` forgets what was spent.
- Run it again to go on after a stop: finished accounts and clients are skipped, and an answer
  already paid for is used again if the question is the same.
- Run `rules` on the same day as the adviser it is compared with. Another day's run is not compared.
- After any change to the instructions, a limit or a pass mark, move `SEEDS` and `HEALTHY` on in
  `simulator/proof.py`. Accounts whose answers were seen prove nothing.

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

## Reels (clip editing)

Run Reel Studio (its own folder, with its API and worker). In its `/admin`, add one client for this
platform and put that key and the server address in `REEL_KEY` and `REEL_URL` here; restart the API
and worker. Without both, the Reels screen says clip editing is not set up. Each client may ask for
20 reels in 30 days. A reel that fails emails the operator; open the job in Reel Studio `/admin`.
Use HTTPS for `REEL_URL` when it is on another machine: clips and the key travel over it.

**Publishing a reel.** An approved reel can be posted on the Page (same switches, mandate and
warm-up as text posts, and `META_APP_ID` must be set) or added to a ready, unlaunched ad plan as a
video ad (same launch: paused, read back, then on). Not yet tried against Meta: try one of each on a
test Page and ad account first. A rejected video ad is not rewritten; the operator is told.
