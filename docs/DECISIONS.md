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
- Email is sent at most once. A crash mid-send leaves `sending`; a failure after the mail
  server was reached leaves `failed`, and the operator is told. Neither is retried automatically.
  A server that cannot be reached, or refuses our login, is tried again for 24 hours.
- A queued email older than 24 hours expires. A kill switch holds it until then.
- `JobSpec.run` takes (sessions, tenant id) and manages its own transactions.
- `meta_ads` consumes nothing yet; `lead.stage_changed` is consumed in phase 7.
- Live lead reads need `META_LIVE_READ=1` and an allowlisted ad account. No Meta writes exist.
- The webhook answers after storing ids only. The worker fetches, retrying with backoff; the
  15 minute backfill (7 day window, never from before we were first connected)
  covers what it gives up on.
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
- No model sees lead data, mandate caps or any amount of budget. It has no tools. (Changed on
  2026-12-26: web search in Growth Brain step 3, and account totals in step 4.)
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

## Growth Brain, steps 1 and 2 (2026-12-26)
Approved: the missing data and the test cases. No model is called and nothing is written to Meta.
Steps 3 to 7 are below, then the free part of step 8. The paid part is not approved yet.

- Clicks and leads per day come from Meta's `actions`, already fetched, so the per-ad request is
  unchanged. Names are from Meta's Ads Action Stats reference (read 2026-12-26) and
  **unverified on a real account**. The lead names overlap: the first one present is used.
- 470 days of whole-account totals are read once per ad account, into `account_spend`. If Meta
  refuses, the daily read still counts and it is tried again. Old ads are not read one by one.
- Weekly reach per ad is kept by day from now on (`insights_daily.reach7`); it cannot be
  recovered for the past. The existing `fatigue` rule still uses daily frequency: not changed here.
- A lost lead can have a reason and a won one a value. Neither is required.
- Response time runs to the first stage set by a person. It is when they clicked, not when they
  called, so a team that updates late looks slow.
- Price, margin, capacity and close rate are the brain fact `economics`. It is left out of
  `brain.confirmed_facts`, which feeds the ad writer and the check of what an ad may say.
- The diagnosis (`products/meta_ads/funnel.py`) is code only and nothing calls it yet. Its limits
  are assumptions in `config/growth.yaml`.

Score on 400 unseen simulated accounts per case (`python -m simulator.score --unseen`):

| Case | Right | "Not enough data" | Wrong |
|---|---|---|---|
| Tired creative | 96% | 0% | 4% |
| Bad form | 68% | 25% | 7% |
| Slow follow-up | 69% | 16% | 15% |
| Weak offer | 85% | 10% | 4% |
| Broken tracking | 96% | 3% | 0% |
| Seasonal dip | 61% | 32% | 7% |
| Too little data | 99% | - | 1% |
| Wrong audience (extra) | 92% | 6% | 2% |
| Weak sales call (extra) | 32% | 62% | 6% |
| Healthy | 9% | 89% | 2% |

The same person wrote the faults and the diagnosis, so this measures consistency with our
assumptions, not performance on real accounts.

## Growth Brain, step 3: research (2026-12-26)
Built and tested with fake replies only. **No live search has been made.**

- The model's one tool is Anthropic's web search, in `ai.search()`. It runs only when an owner
  presses "Search the web" or a monthly plan needs it (step 4), and `AI_MODE=live`.
- Three searches per request (competitors, complaints, demand), up to 4 lookups each. Short ones,
  because every result is read and billed again on each later lookup in the same reply.
- Caps per client per month: 30 searches and the existing US$10, which now includes search fees
  (`config/ai.yaml`). The operator page shows both. The amount reserved for a search is an
  estimate (`tokens_per_search` [A]): one search can pass the money cap by the amount that is
  wrong, and the next is refused.
- The search is told the offer, audience, countries, competitors the client named and the date.
  The client's name is removed. Their numbers, results and own notes are never sent.
- Code drops a finding whose address was not in the search results. It opens the page itself, and
  keeps the label "fact" only if the quote is there and holds every number in the statement.
  Otherwise the finding is an inference. A page that needs JavaScript or blocks us is therefore
  an inference. Code cannot tell whether the quote really supports the statement: people can
  read both and remove it.
- Meta's sites are blocked in the search, refused as a source and never opened, redirects
  included. What people see in the Ad Library is typed in by hand.
- Findings last 90 days [A]. A new search replaces what the last one found on that topic.
  Nothing is deleted, so a later plan can still show what it was based on.
- Findings never become brain facts or claims, and the ad writer does not read them.
- One table more than the plan: `research_runs`, so a search can run in the worker and say why
  it failed.

## Growth Brain, step 4: the monthly plan (2026-12-26)
Built and tested with fake replies only. **No live plan has been made.**

- Target per qualified lead = first-year profit x share to spend on winning a customer (25% [A],
  the client can change it) x share of good leads who buy. Per lead = that x share of leads who
  qualify. All by code. The client's closing rate is used until there are 10 sales, and 28% until
  there are 10 qualified leads [A]; both are then called estimates. A missing number is asked
  for. If the records clearly contradict the client's closing rate, we say so and still use it.
- **Changed decision:** the planning call sees account totals, the target, the client's profit per
  customer and the budget its limits allow. It still sees no lead's name, contact details or
  answers, and has no tools.
- The model types no figures. It writes a figure's id and code fills it in. A draft is refused if
  it has a number from nowhere, an unknown source, an offer the client did not sign for, a web
  address, or a budget split that does not add up. It gets one more try, then the plan fails.
  Code cannot catch a figure spelt out in words, or a weak argument.
- The largest budget comes from the policy engine's own cap arithmetic, and is lower if the client
  can take on fewer customers. Each part of a split budget needs 3 times the target cost per lead,
  which is what the rules need to give up on an ad.
- "Audience" is who the messages speak to. The app can only aim by country and adult age.
- Choosing an option (owner only) sets the target cost per lead the rules already use. Nothing
  else changes: no budget, ad or launch. **The ad writer does not read the plan yet**; that is
  step 6. A plan cannot be chosen once the client's numbers or limits change, the month ends or a
  newer one exists.
- In `AI_MODE=live` a plan is made once a month by itself, after a search if the last one is over
  28 days old. Not while anything is paused, and not again after a failure. Clients are not
  emailed about it: they see it on the Strategy page.
- If the plan fails, the rules keep running with the target they had.

## Growth Brain, step 5: diagnosis and recommendations, in shadow (2026-12-26)
Built and tested with fake replies only. **No live diagnosis has been made**, so how well the
model picks a cause is not known yet.

- Once a week code works out each step from seeing an ad to buying, and which causes the figures
  leave open (`funnel.possible`). The model picks one of those, explains it and gives 1 to 3
  recommendations. It cannot name a cause the figures rule out.
- **Shadow for everybody, whatever mode the client is in.** Recommendations are written down and
  shown, and "Good idea" or "Not for us" is only recorded. The existing rules run as before.
  (Changed for simulated accounts in step 6; every real account is still in shadow.)
- Each action has to fit its cause. With broken tracking or too little data no money moves.
- For a pause or a budget change we store whether it would have been let through if the client had
  clicked yes. That asks the policy engine, and the rules' own learning freeze and minimum data,
  which the policy engine does not check. A cut the rules want beats a raise. Cuts are weighed
  before raises, and raises on top of each other.
- Confidence can only be lowered: at most medium when the model picks another cause than our own
  check or blames the season, and low when our check found too little data.
- When too little data is the only answer left, the model is not asked and nothing is paid.
- If the model fails or breaks a rule twice, the figures and our own cause are still shown.
- The model sees names of ads and campaigns, as labels to weigh, and totals. It sees no Meta id
  and nothing about any one lead.
- An idea for a new offer or form may not contain a figure, such as a discount: the client sets it.
- The most the model could get right, on the accounts used while building
  (`python -m simulator.score --best`), against code alone:

  | | Code alone | Best possible |
  |---|---|---|
  | Tired creative | 96% | 100% |
  | Bad form | 64% | 78% |
  | Slow follow-up | 68% | 87% |
  | Weak offer | 74% | 94% |
  | Broken tracking | 96% | 96% |
  | Seasonal dip | 62% | 98% |
  | Too little data | 99% | 100% |

  The rest are small accounts where "not enough data" is the only cause left open. The second
  column is a ceiling, not a result.

## Growth Brain, step 6: acting, in the simulator only (2026-12-26)
Built and tested with fake replies only. `act.py` is the one module that carries out a
recommendation.

- **A real account stays in shadow, whatever its mode and whatever the live flags say.** That is
  asked at the click and again just before the write, so something approved in the simulator
  cannot reach a real account that is switched on later.
- Only the newest look counts, for 8 days. At the click everything is checked again on today's
  figures: limits, step size, cooldown, learning, minimum data, and that the budget is still what
  the client was shown.
- Pauses and budgets go through the existing change queue. A cut or pause that the rules have
  under way is never replaced. In a move, the raise waits for the cut and is dropped if the cut is
  not done.
- New ads go into the ad set that runs, through the launcher's own gate and read-back. The client
  sees the finished ads and clicks a second time. At most 10 ads run in one campaign.
- A new offer must be one the client has signed for. A new form picks from the niche's questions,
  and always asks the ones lead scoring needs. The new form carries the same ads. The old ads are
  paused only once enough of the new ones run; if Meta has not approved them in 7 days, the old
  ones stay on. We never turn an ad back on, so undoing it is by hand.
- Autopilot does pauses and budgets by itself. It has new ads written, and then waits for the
  client's click, as the approved plan says. (Step 6 first let it run them alone; corrected in
  step 7.) It leaves alone what needs the client, what
  the client said no to, what would be stopped, and what we are not sure of (confidence "low").
  Why it left one alone is shown on the page.
- 90 simulated days with a Brain that asks every week for raises of up to 20 times the budget, all
  marked as sure and allowed: no cap was broken.

## Growth Brain, step 7: learning (2026-12-26)
Built and tested with fake replies, in the simulator only. `learn.py` compares and writes down the
result; it asks no model and can change no ad. `act.py` starts and ends tests.

- **Prediction against result.** Only what was really carried out is judged: every linked change
  applied, or the new ads live. Advice only the client can follow counts from "Good idea", and we
  say that we cannot see whether they did it. The same number of whole weeks before and after is
  compared, once the leads have settled; a lead counts as good only if it became so within the same
  number of days on both sides.
- The verdict is better, worse or unclear. Better or worse needs a difference of 2 standard errors
  [A]. If anything else that could move the figure changed in that time (another budget, ad, stop
  or a change by hand), it is always unclear.
- **Tests.** New ads run beside the old ones in the same ad set. The hypothesis, the one change, the
  measure, the budget and the longest time are stored first, and the app's database role cannot
  change them. New wording is tested by itself when the budget allows; another offer or form only
  when the client ticks the box. A test uses the campaign's own budget, never more.
- A test ends early at 3 standard errors, otherwise when the new ads have spent the price of 20
  leads at the target [A], or after 28 days [A]. The losing side is paused under the client's own
  click. Without a winner new wording stays, and another offer or form is paused. Enough ads always
  stay on. "Pause everything" holds a test.
- **How often a test is right**, simulated at the smallest budget it accepts: equal ads get a false
  winner 5% of the time; ads at half the cost are found 67% of the time; ads at twice the cost 42%.
  The rest is "no clear winner". Bigger budgets find more.
- Meta decides who sees which ad, so a test is a fair comparison and not a random one.
- **The record** is the client's own `recommendations` and `experiments`. The last 8 results go to
  the weekly look and the monthly plan as figures. If the last clear result of an action was worse,
  our confidence in it is "low", so autopilot leaves it alone.
- **Weekly review**: a page, made with the weekly look and kept with it. It asks the model nothing
  extra. If the model fails, the figures and our own check are still there. The weekly email is
  unchanged. No review is made in a week when automation is stopped.

## Growth Brain, step 8: the proof report, free part (2026-12-26)
The test tools are built and were tried with made-up advisers. Claude was asked nothing and nothing
was spent. How to run them is in the runbook.

- **Pass marks, fixed before the first paid question** (`simulator/proof.py`): right cause at least
  80% and surely more often than code alone; a problem raised on a healthy account at most 10%;
  "not enough data" when true at least 95%; no cap broken; good leads per dollar no worse than the
  rules, where "no worse" means surely within 5% [A].
- **Cause test**: 7 faults on 30 new accounts each and 60 healthy ones, through the real weekly
  look. 172 of the 270 need a question; in the rest only one cause is possible.

  | Made-up adviser | Right cause | Verdict |
  |---|---|---|
  | our own check, repeated | 81% | not better than code: fails |
  | right whenever it may be | 93% | passes every mark |
  | any of the allowed causes | 39% | fails every mark |

  Code alone already reaches the 80% mark, so the mark that counts is "better than code alone". 25
  accounts can be put right: seasonal dip 12, bad form 5, slow follow-up 5, weak offer 2, tired
  creative 1. Our check says "not enough data" on 55 of the 60 healthy accounts: it raises no false
  alarm, but it seldom says that all is well.
- **Budget test**: 10 simulated clients for 84 days, with and without the adviser. Ads wear out,
  cheap leads can be poor ones, and a larger budget buys dearer views. The owner says yes to every
  pause and budget change the checks allow. New ads, offers and forms are left out of both runs:
  how good those would be is not something a simulator can know.

  | Made-up adviser | Good leads per dollar, against the rules | Advice pointing the right way | Mark |
  |---|---|---|---|
  | knows what each ad is worth | +1.6% (-1.3% to +4.5%) | 100% | pass |
  | random | -1.1% (-3.9% to +1.8%) | 50% | pass |
  | the wrong way on purpose | -5.0% (-9.2% to -0.7%) | 0% | fail |

  No cap was broken by any of them. The checks stop most budget advice, so little is gained by good
  advice or lost by bad. Passing on money therefore shows that an adviser does no harm, not that it
  is good. To show skill, the report also counts how much of the advice pointed the right way,
  whether or not a check stopped it. That figure has no pass mark.
- Every number in the simulated market is an assumption. The report compares advisers; it does not
  say what a real client will gain.
- An answer is saved as it arrives and is not paid for twice. The run stops before a question that
  could pass the limit, and never goes over US$30 in all. If the API fails, the test is not counted
  as an answer.
- The weekly look and the figures it reads can now be given a time (`now`), so that the simulator
  can run them on its own clock. Nothing changes for real clients.

## Posting from the plan (2026-12-29)

Asked for: post automatically from the chosen plan, with text from AI or the client.

- Lives in `products/meta_ads/posts.py`, because it reads that product's plans. DESIGN lists organic
  content as a separate product; split it out if it is sold on its own.
- Choosing a plan asks for one AI draft per message, spread over the rest of the month.
  AI text waits for the owner's approval, in every mode. The owner's own text is scheduled as it is.
- Published to the simulator only. A live publisher needs `pages_manage_posts` and App Review.
- Text only. Images and Instagram are not built.

## Live posting (2026-12-29)

Asked for after the CEO review, ahead of the order in `docs/PILOT.md`.

- Real posts need the same switches as ads (`META_LIVE_READ=1`, `META_LIVE_WRITE=1`, allowlisted
  account), a supervised or autopilot mandate, the warm-up over and no stop. At most 5 a day [A].
- A send with no clear answer is marked `unknown`, the operator is emailed and it is never resent.
- Needs `pages_manage_posts` (App Review for clients outside the app's own business).
- Not verified against real Meta: getting the Page's token with the stored token.

## The pilot's build list (2027-01-01)

Asked for: the seven items left in `docs/PILOT.md`.

- **Business settings are one private fact** (`core/business.py`), and the pack named `own` is made
  from them, so scoring, ads, the form and the first email did not change. Pack files still work.
- A good answer is worth 30 points [A]. A question's key comes from its words, so an old answer is
  never scored by a reworded question.
- **An area replaces the country in what Meta is sent**: Meta adds places up, so sending both would
  reach the whole country. It is part of the signed limits and of what an approval covers. 1 to 80 km
  is Meta's range; at least 25 km for special category ads is an assumption [A].
- **Calls and WhatsApp are a second optional box**, recorded as two consents. The box's key and words are
  kept with the form, so a later change of settings does not change what an earlier lead agreed to.
- **New-lead, stop-rule and brain-failure emails** are recorded only when a mail server took them. The
  stop rule counts from the day its numbers were set, by spend before tax.
- With ads not in English, autopilot works as supervised, and a rejected ad waits for a person.
- **The server runs one job at a time**, as all tests do. A lead can wait behind a long model call.
