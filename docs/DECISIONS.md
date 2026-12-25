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

## Phase 1
- Every action except `pause` must state the campaign's resulting daily budget and passes every
  check, whatever kind it declares. Lowering an existing budget skips only the cap checks.
- In supervised mode the optimiser's pauses wait for a click. The watchdog does not.
- Weekly and monthly caps must hold both for the rest of this period and for a full later one
  (7 and 31 days). The multiples this needs changed in phase 6 (below).
- Weeks start Monday. Meta's week start is unverified.
- Meta's developer docs say a day can spend 25% over the daily budget
  (developers.facebook.com/docs/marketing-api/bidding/overview/budgets, read 2026-12-24).
  `config/policy.yaml` keeps 1.75 until the weekly behaviour is confirmed.
- Policy verdicts are written to `audit_log`; the `decisions` table arrives in phase 3.
- `load_controls` loads mandate, mode and kill switches. Account, budgets and spend are not
  stored until phase 3, so until then only pauses can be allowed.
- Vault master keys come from the environment. Move to a managed KMS before real client tokens.
- The migrator database user must be a superuser or have BYPASSRLS (operator kill switch).
- Deferred: brand asset upload and object storage (with creative, phase 4); revoking Meta
  tokens on account deletion (with connections, phase 2).

## Phase 2
- A first reply needs the ticked consent box, even though it answers an enquiry.
- Email is sent at most once. A crash mid-send leaves `sending`; a failure leaves `failed`.
  Neither is retried automatically.
- A queued email older than 24 hours expires. A kill switch holds it until then.
- `JobSpec.run` takes (sessions, tenant id) and manages its own transactions.
- `meta_ads` consumes nothing yet; `lead.stage_changed` is consumed in phase 7.
- Live lead reads need `META_LIVE_READ=1` and an allowlisted ad account. No Meta writes exist.
- The webhook answers after storing ids only. The worker fetches, retrying with backoff; the
  15 minute backfill (24 hour window) covers what it gives up on.
- Email goes through SMTP, so any provider works. Phone and SMS follow-up are not built.
- Lead and Leads screens are not built: there is no web app yet.

## Phase 3
- "Pause everything" also pauses the ads: the watchdog treats a client's own tenant-wide switch
  as a reason to pause, if the mandate lets it pause. Operator switches do not pause ads.
- The watchdog has its own process, database role and Meta client, and imports no product or
  policy code. It reads spend from Meta itself, so it works when sync and optimiser are down.
  Caps are reached at `spend >= cap`. It never unpauses.
- Watchdog alerts are log lines and dashboard entries. Telling the client by email is not built.
- Live pause needs `META_LIVE_READ=1`, `META_LIVE_WRITE=1` and an allowlisted ad account.
- The optimiser has no code that writes to Meta. Every proposal is stored with the policy
  verdict. Proposals need the tenant's target cost per lead, offer and locations (settings).
- Not built: "tracking broken / landing page error" hard stop (no signal to read yet), ranking
  by cost per qualified lead, spend_ledger (daily spend is summed from insights_daily).
- Leads and qualified leads come from our CRM by ad id. Meta's own lead count is stored raw
  (`insights_daily.actions`) but not shown: its action name is unverified.
- Spend units (major) and daily_budget units (minor) are unverified until the gate comparison.
- Ad tables live in `products/meta_ads/migrations`.
- No Playwright tests yet: the dashboard needs a real Clerk app to sign in.

## Phase 4
- Model, effort, prices and the monthly AI budget per tenant are in `config/ai.yaml` [A].
  Model `claude-opus-5-6` with the API's automatic fallback for declined requests. It needs
  30-day data retention on the Anthropic organisation.
- Budget: the worst case is reserved before each call and replaced by actual use. A failed call
  keeps its reservation unless the API rejected it. Over budget means no call.
- Content Studio / LeadForge code was never provided, so the reservation is written here.
- No model sees lead data, mandate caps or any amount of budget. It has no tools.
- Website reader: one page (no link following), public addresses only, connects to the checked
  address. Its output is unconfirmed facts and unapproved claims; a claim is kept only if its
  quote is on the page.
- Ads are built only from confirmed facts and approved claims. Code rules run on every ad; the
  AI reviewer can make a verdict stricter, never looser. Failing to review blocks.
- "Fix" ads are shown with reasons; there is no automatic rewrite.
- Compliance results are stored on the creative, not in a separate `compliance_checks` table.
- One square 1080x1080 template. No photos, screenshots or AI images yet.
- A plan left `working` by a crash stays so; request a new one.
- No Ads gallery page yet (the API serves it; the web app needs Clerk). Website reading runs
  inside the request.

## Phase 5: launcher and reconciler (2026-12-24)

- The unique name is `{tenant}_{plan}_{mandate}_{kind}_{uuid}`, saved before anything is created.
- The campaign is switched on last, so a launch stopped half way delivers nothing.
- One writer per ad account is a Postgres advisory lock, not a Celery queue.
- Three errors with no successful write in between stop the queue until the owner retries.
- Reconciler compares the configured status, name and daily budget. It never writes to Meta.
- `advantage_audience` is 1, `age_min` 18, countries only, automatic placements.
- Creative features opted out: the five whose OPT_OUT shape Meta documents (text overlay,
  image touch-ups, description automation, relevant comments, product extensions). The design
  says to set each one; Meta lists about 50, most undocumented. Check previews on a real account.
- Lead form: higher-intent review on, FULL_NAME and EMAIL. No work email or SMS verification yet.

Unverified against a real account (official pages did not settle them):
- `daily_budget` in minor units; `bid_strategy` LOWEST_COST_WITHOUT_CAP accepted as sent.
- The image upload reply shape; listing lead forms and creatives by name.
- Whether a System User token may create lead forms (the guide uses a Page token).
- How soon a new object shows in a list after a timed-out create. We wait one minute.
- Special ad categories (EMPLOYMENT) may need `special_ad_category_country` and other
  targeting limits. Do not launch a recruitment ad live until checked.

## Phase 6: supervised and autopilot (2026-12-24)

- **Cap math tightened.** The old check allowed one heavy day per week. Meta's week (Sunday to
  Saturday) does not line up with a mandate week (Monday), so one mandate week can hold most of
  one Meta week plus the first day of the next. The check now assumes a day up to 1.75 x and a
  Meta week up to 7 x the daily budget. A weekly cap must be 8.75 x the daily budget (was 7.75)
  and a monthly cap up to 35 x (was 31.75) before it stops limiting the budget.
- Meta's developer page confirms 25% over on one day. It does not state the weekly limit; that
  is an assumption [A] in `config/policy.yaml`. The 8.75 x bound also covers 25% every day.
- The optimiser writes only two things: pause, and a campaign's daily budget. It never unpauses.
- One open change per target; a newer decision replaces it. Unclicked changes expire in 24 h.
- A budget that no longer matches what the decision saw was changed by hand: left alone.
- Launch writes count toward the 10 writes a day, so no budget change on a launch day.
  Pauses are never limited.
- Proposed steps are cut to the mandate's `max_step_pct`.
- Not enforced in code: the promotion checks before autopilot (the operator does them with
  `apps.set_mode`). Fatigue and quality guard are advice; no new creative batch is started.
- Not built: ranking by cost per qualified lead, email alerts, `spend_ledger`.
- The 90-day simulation leaves the watchdog out, so the policy engine holds the caps alone.
  CI runs it with 50 clients (`SIM_TENANTS`).

## Audit, 2026-12-24: phases reopened

- **Phase 2 REOPENED**: launched forms and score rules used different keys.
- **Phase 5 REOPENED**: token in stored errors, no currency check, partial read-back, no
  Meta-side spend cap, preflight never run.
- **Phase 6 REOPENED**: incomplete spend counting, spikes checked once a day, and a
  simulation that injected no failures.

Phase 7 is not started. No live write to Meta until the owner approves.

### Fixed on 2026-12-24 (phases stay reopened until the owner closes them)

Choices made while fixing, each open to the owner:

- A campaign's Meta spend cap is one month's mandate cap, and Meta counts it over the
  campaign's whole life: after spending that once, the campaign stops for good.
- Preflight runs before every mode change, including a move down to shadow. "Pause
  everything" never depends on it.
- A rejected ad is rewritten once. Under a supervised mandate it goes to the operator
  instead, because nobody has approved the new words.
- Nothing is written for 3 days after an ad account is connected. A launch asked for in
  that time is blocked and has to be asked for again.
- Budgets of campaigns we paused are not counted against the caps; their spend is.
- With Meta overspending past its own allowances and reporting a day late, caps are
  overshot by up to what can be spent unseen. Nothing in software prevents that.

### Before the live test, 2026-12-24 (open to the owner)

- An operator kill switch pauses every campaign in the covered ad account, the client's own
  included, as the client's own "Pause everything" and the cap stops do.
- A day of reporting delay is assumed [A]. Today's cap holds back only the 15 minutes between
  checks, so within one day a late report can still mean an overshoot.
- The reserve raises the smallest mandate: weekly 14.1 and monthly 36.8 times the daily budget.
- An approved pause or budget cut no longer expires. A raise never replaces an open one.
- Moving to shadow skips preflight and does not restart a stopped write queue.
- Meta spend caps are not updated in shadow mode; the old cap stays.

## Phase 7: CRM feedback (2026-12-24)

Built on the owner's "proceed with next phase". The gate (events matched in Events Manager) is
**not met**: nothing has been sent to real Meta.

- Every stage of a Meta lead is sent once, the first time it is reached. Only Meta's lead id is
  sent: no name, email or phone. A lead Meta cannot match by id is not matched at all.
- Sending is a write to Meta: it needs the live write flags, and waits during warm-up, on a
  restricted account and under any kill switch. After 7 days an event is dropped and you are told.
- **The goal is not switched automatically**, unlike DESIGN section 9. The API name of
  "Conversion Leads" was not on the pages read. You get one email when an account qualifies
  (250 leads in 30 days, 1% to 40% qualified within 28 days) and switch it in Ads Manager.
- Unverified: the reply to the events call, the token permission it needs, and whether CRM
  events must be wrapped in `data` (we do, as the general Conversions API page shows).
- The client's privacy policy should say that lead stages are shared with Meta.

## Phase 8: onboarding, billing, operator console (2026-12-24)

Gate "a new client goes live without code changes": met **against the simulator only**, by
`tests/test_onboarding.py`. Ads can run from day four, after the 3 day warm-up.

- **No payment provider is chosen** (DESIGN open decision 3). Invoices are recorded and you mark
  them paid. No code takes money. Pricing is in `config/pricing.yaml`.
- Invoices are not tax invoices (no tax fields), and deleting a tenant deletes them. Keep your
  accounting records elsewhere.
- The console has its own database role: it cannot read leads, contacts, messages or tokens.
  Operators are the Clerk user ids in `OPERATOR_USER_IDS`.
- A client's "Start" reaches supervised only, once. Later mode changes are the operator's.
- A client connects only a Page their own Facebook login lists. They type the ad account id and
  dataset id: no documented endpoint for listing them was found.
- Budget fit: "refuse" under 10 leads a month [A] (`config/onboarding.yaml`). The suggested caps
  include the reserve, so the daily ad budget is about the monthly budget divided by 37.
- Not built: logo and photo upload screens, reading the website from the web app, the test lead
  form (the client still makes one in Meta by hand), message cost and support hours per client.
- Unverified: the whole Facebook login against Meta (dialog URL, token exchange, Page list, Page
  subscription), and every web screen in a browser (needs a Clerk app).

## Phase 9: App Review preparation (2026-12-24)

Gate "three paying clients": **not met**. It needs your submission, Meta's approval and two more
clients. The pack is docs/APP_REVIEW.md.

- The data deletion callback records each signed request for you to complete; nothing is deleted
  automatically, because Meta sends only an app-scoped user id.
- Privacy, terms and deletion pages are drafts, not legal advice.
- Reach and clicks are read once for the last 7 days, not added up day by day.

## Audit fixes for phases 7 to 9 (2026-12-24)
- Cancelled months are never billed (`subscriptions.months_before`, core_0010).
- A business is deleted only once any ads we launched are confirmed paused, or the person
  deleting says they checked Ads Manager.
- One business per Page and per ad account. Reconnecting releases the old ones. Connections made
  before this have no ad account route until they reconnect.
- **Lead stages are held while the product is in shadow mode** (judgement call). DESIGN says send
  events from day one; shadow is documented as writing nothing. Held events go once the mode is
  supervised, and expire after seven days. To reverse: the mode check in
  `crm_feedback._may_send`.
- Refused event batches are halved, at most 40 calls a run.
- The operator can switch a product off for one client. Only the operator can switch it back on.
  It stops jobs and events, not ads already running: that is what the stop switches are for.
- Margin shown to the operator is money paid less AI cost only.
- Clients choose lead questions from their industry pack only, because scoring reads those keys.
- Not built: photo upload. Nothing in the ad renderer could use a photo yet.

### Found by auditing those fixes (2026-12-24)
- A product switched off still records leads and events; only its jobs stop.
- Lead questions that a score rule reads are required. With this pack that leaves one optional.
- Refused lead stages are tried after new ones (`crm_events.refused`, meta_ads_0011). A run stops
  at 40 calls if nothing is accepted, otherwise at 500.
- A delete engages the tenant stop before pausing; the stop stays if the delete is refused.
- Stages that age out in shadow mode raise no alert.


## Leftover items (2026-12-25)

Built, replacing the older "not built" notes above:
- The client is emailed when ads are paused or the account is restricted, and gets a weekly
  report of their own numbers. The report is composed by code, not written by AI.
- Autopilot needs preflight, 10 Meta leads followed up, no rejected ad, and the operator's
  confirmation that the decision log was reviewed.
- With 10 or more qualified leads in a campaign, weak ads are judged by cost per qualified lead.
- Fatigue asks for a new batch of ads (not in shadow mode, one per 14 days). Launching it is
  still a click.

Still to build: stopping ads when a link breaks, recording support hours and message cost,
photo upload and photos in ads, sending a test lead from the app.
