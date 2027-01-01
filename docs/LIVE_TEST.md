# Live test

Six stages. **Each needs the owner's approval before it starts**, and a yes for one stage is
not a yes for the next. Nothing below has been run against real Meta. Stop at the first
surprise and write down what you saw.

Use a test ad account with **nothing else running in it**: every stop pauses every campaign in
the account. Keep Ads Manager open. Menu names and field names are from Meta's docs and SDK
and may differ; a difference should block, not pass.

## Before stage A (no calls to Meta)

- [ ] Services up, then `uv run python -m core.migrate`, `python -m core.niche`,
  `python -m apps.scrub` (docs/RUNBOOK.md).
- [ ] `.env`: database URLs, vault keys, SMTP, `OPERATOR_EMAIL`, `EMAIL_MODE=smtp`,
  `META_LIVE_ALLOWED_AD_ACCOUNTS=act_<test account>`, `META_LIVE_READ=0`, `META_LIVE_WRITE=0`,
  and no `META_SIMULATOR`.
- [ ] `uv run python -m core.alerts` arrives in your inbox (first real email test).
- [ ] Tenant created; `meta_ads` and `followup` installed; legal name; brain facts `offer`,
  `privacy_url`, `booking_link`, `contact_email`, and the Business settings page saved.
- [ ] Meta setup from docs/META_SETUP.md, then `python -m apps.connect_meta ...`.

**Connecting starts a 3-day warm-up.** Stages C and D cannot write until it ends.

## A. Read only

`META_LIVE_READ=1`, `META_LIVE_WRITE=0`. No Meta writes are possible. No watchdog yet: it
refuses to guard an account it may not write to.

```powershell
uv run python -m apps.live_test check TENANT_ID
```

Pass when:
- [ ] `token_and_permissions`, `asset_roles`, `account_active`, `payment_method`,
  `restriction`, `currency_timezone`, `page_published`, `lead_terms`, `privacy_url` are `ok`.
  `test_lead`, `special_category`, `budget_cap` may still fail here.
- [ ] Currency and timezone are those Ads Manager shows.
- [ ] Spend this month equals Ads Manager. Off by 100x means the unit assumption is wrong.
- [ ] A `FAIL` you did not expect is understood: the field name may be wrong on our side.

## B. One test lead through scoring and email

`META_LIVE_WRITE` stays 0: our code writes nothing to Meta. **You** change two things in Meta:
subscribe the Page to `leadgen` (META_SETUP phase 2), and make a small test form by hand with
the consent checkbox. API and worker running, with a public HTTPS `PUBLIC_URL`.

- [ ] Send one test lead with Meta's lead ads testing tool, answering with your own email.
- [ ] It appears in the CRM once, not twice, and the signature check passed.
- [ ] A follow-up reaches your inbox. Note the time from submit to arrival (goal: 2 minutes).
- [ ] The unsubscribe link works.
- [ ] Score: a form made by hand may not carry our keys (`staff_count`, `timeline`), and the
  testing tool may send dummy answers. Then "needs review" is the right result, not 0.
  Scoring on our own form is checked in stage C.
- [ ] `apps.live_test check` now shows `test_lead` ok.

## C. One PAUSED campaign, every field compared, then deleted

Needs: warm-up over, a signed mandate, `python -m apps.set_mode TENANT_ID supervised`
(preflight passes), and a ready plan with **one** ad (`POST .../meta-ads/plans` with
`{"ads": 1}`, `AI_MODE=live`, costs model money). Set `META_LIVE_WRITE=1` **for this one
command only**; leave it 0 for the API, worker and watchdog.

```powershell
uv run python -m apps.live_test paused TENANT_ID PLAN_ID 1000
```

It creates the form, campaign, ad set, creative and ad, all PAUSED, compares every field,
and deletes the campaign. It has no step that switches anything on.

Pass when:
- [ ] Every line says `matches`. A `MISMATCH` names the fields: send them back to be fixed and
  run the stage again. The lead form's consent layout is the least certain.
- [ ] Before it deletes, or in Ads Manager's history: nothing was ever Active; spend is 0.
- [ ] The campaign carried a spend limit, and Meta accepted its value. Meta may refuse limits
  under about US$100: note what happens.
- [ ] The campaign is deleted. The form, creative and image remain (they spend nothing);
  archive the form by hand if you like.
- [ ] Send a test lead on the form this created: it is scored, not "needs review".

## D. One small ad, then every stop

Smallest sensible numbers for a A$10 daily budget: mandate daily A$20, weekly A$150, monthly
A$400, `watchdog_may_pause` true. Set `META_LIVE_WRITE=1` for the API, worker and watchdog.
Start the watchdog first and see it log `checked 1 tenants`.

```powershell
uv run python -m apps.watchdog.main
```

Launch the plan from the dashboard with daily budget A$10. Then:

- [ ] It is Active in Ads Manager, the campaign has a spend limit, the reconciler reports
  nothing.
- [ ] Change its budget by hand: reported within 15 minutes. Change it back.

After each test below, release the switch and restart the campaign **by hand** in Ads Manager
(we never unpause). Note how long each pause took.

- [ ] **Pause button** on the dashboard: paused at once, shows "paused" only when Meta says so.
- [ ] **Platform switch:** `uv run python -m core.killswitch on "drill"`, paused within 15
  minutes, then `off "drill over"`.
- [ ] **Product switch:** add `product meta_ads` to the same two commands.
- [ ] **Account switch:** add `account act_<id>` to the same two commands.
- [ ] **Watchdog cap:** sign a mandate with daily A$5. Once today's spend reaches about A$4.80
  the campaign pauses within 15 minutes. Note how far spend overshot and how late Meta's
  figure was. Then sign the normal mandate again.
- [ ] **Alert for a failed pause:** remove the token's `ads_management` permission (or the
  person's role on the account), press the pause button: it shows "not confirmed" and you get
  an email. Restore it.
- [ ] Next day: spend in the product equals Ads Manager. Record the reporting delay you saw.
  It decides `report_lag_hours`.

Then end the test: pause the campaign, `META_LIVE_WRITE=0`.

## E. CRM stages reach Meta (phase 7 gate)

Separate approval. Needs stage B's test lead, a CRM dataset made in Events Manager (Connect
data sources, CRM) and warm-up over. Reconnect with its id:
`python -m apps.connect_meta TENANT_ID PAGE_ID AD_ACCOUNT_ID CONSENT_KEY "TEXT" DATASET_ID`.
Set `META_TEST_EVENT_CODE` to the code in Events Manager's Test Events tab, and
`META_LIVE_WRITE=1` for the worker **with nothing waiting to launch or change**.

- [ ] Move the test lead to contacted, then qualified, in the CRM. The `crm_events` job runs
  hourly.
- [ ] Both, and the first "new" stage, show in Test Events within the hour, matched by lead id.
- [ ] No `CRM events not accepted by Meta` email. If one arrives, keep its reason: the payload
  wrapper, permission or reply shape may be wrong on our side.
- [ ] Remove `META_TEST_EVENT_CODE` and set `META_LIVE_WRITE=0`. Test events still count in
  Meta's data.

## F. Claude acts on the real account

Only after stages A to D pass, with `AI_MODE=live`. It spends real money without a click in the
last step. Set `META_CLAUDE_AD_ACCOUNTS=act_<the account>` for the API and worker (not before),
with `META_LIVE_WRITE=1`. Use an account that was never used with the pretend one.

- [ ] Smallest mandate that is useful, for example daily A$20, weekly A$150, monthly A$400.
- [ ] `python -m apps.set_mode TENANT_ID supervised`. For a week, read "Claude's choices" each
  day. Nothing public or that spends happens without your click.
- [ ] Both the pages "Claude's choices" and "Recommendations" say this is a real ad account.
- [ ] Launch the first ads yourself from the Ads page.
- [ ] Approve one piece of advice and compare Ads Manager with what was shown.
- [ ] Before autopilot: read every ad and post Claude wrote that week. Would you have published
  each one? If not, stay supervised.
- [ ] `python -m apps.set_mode TENANT_ID autopilot reviewed`. Check Ads Manager twice a day for
  a week.

To stop: "Pause everything" on the dashboard. To lock Claude out again, empty
`META_CLAUDE_AD_ACCOUNTS` and restart the API and worker.
