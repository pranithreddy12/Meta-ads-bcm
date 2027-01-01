# Pilot plan: prove it first

Agreed in the CEO review of 2026-12-29, reviewed again on 2026-12-31 and 2027-01-01 (scope held:
no new features beyond what the pilot needs). **The eight items to build are built and tested on the
pretend account (2027-01-01).** Nothing below has been run against real Meta or the real
model. One business has agreed to be the pilot. The wider goal is in [VISION.md](VISION.md).

## Agreed terms

| | |
|---|---|
| Success measure | Cost per qualified lead. No past numbers, so the first weeks measure a starting point. |
| Budget | ₹30,000 a month **including 18% GST** (a test figure). Sign limits of about ₹25,400 before tax. Check the tax on the client's Meta billing page. |
| Stop rule | Pause and review when ₹12,700 is spent with fewer than 5 qualified leads. The app emails you and the business once; a person pauses. |
| Claude's mode | **Supervised**, after live test stages A to D. It picks and drafts; anything public or that spends waits for a click. Autopilot is a later decision. |

Still open:

- The business has to define "qualified" in writing before the first ad.
- Who pays the ad spend and the service.
- How long to measure (suggested: until about 30 qualified leads).

With no target cost per lead, nothing is paused or raised because of what a lead costs. Someone
has to watch for ads that spend without getting leads.

## Built

All eight, tested against the pretend account and a pretend mail server only. Left open by them:

- **Reel Studio is not inside the production file.** Its code is a separate project, and
  [AD_CONTENT.md](AD_CONTENT.md) gives it its own server. The file connects to it (`REEL_URL`, `REEL_KEY`).
- **The outside monitor** (order, step 7) hears only from the backup so far, not yet from the worker
  and watchdog.
- **Ads in another language** never go out on Claude's word alone: our word rules read English. The
  email consent line and reels stay in English.
- **How Meta shows a map point when read back** is taken from its documents. Live test stage C
  creates it paused; an unexpected extra field stops the launch there (`PIN_DEFAULTS` in
  `products/meta_ads/meta/readback.py`).
- **Campaigns not made by this app** get no budget raises while a signed area is in force: we do not know
  where they show.

The list as it was agreed:


1. **The business enters its own settings in the app** (decided 2026-12-31: nothing specific to
   one business lives in a file or in code). See "What the business enters" below. This replaces
   the earlier choice of a hand-written industry pack, and is new work beyond the held scope.
2. **Failure email:** after 3 failed brain turns in a row, one email a day to the operator, saying
   when the AI budget is used up. With a test. Today a failed turn shows only on the Claude page.
   Depends on item 7.
3. **Production compose file** for one server: API, web, worker, scheduler, watchdog, Reel Studio,
   database, queue and file store, all restarting by themselves, with HTTPS and a backup job.
4. **Phone number on the lead form**, with consent wording that covers calls and WhatsApp: the
   business follows up by phone or WhatsApp. Needed before live test stage C. Store phone and
   WhatsApp consent apart from email consent (today only email is recorded,
   `products/meta_ads/ingest.py`). The lead screen marks "Did not agree to calls". The box stays
   optional.
5. **City or area targeting**, from the business's input: the pilot sells in one city or area,
   and ads can target only whole countries today. Needed before live test stage C. The business
   gives a map point and a radius in km; it goes into the signed limits and is read back from
   Meta like every other targeting field. Reject out-of-range values and show a map link so a
   person can check the point. Check Meta's smallest radius, and the special ad category rules,
   before building.
6. **New-lead email to the business**, one per lead, linking to the lead in the app and carrying
   no personal details. Needed before live test stage C. Send from the stored leads, not from the
   webhook, so leads found by the backfill are told too, and keep retrying until it is sent.
7. **Email must be true.** A notice is recorded as "client told" only when a mail server accepted
   it, and the production server refuses to start without email settings. Today the pretend
   mailer records it as told (`products/meta_ads/notify.py`), including "your ads may still be
   running". A failed notice must not be dropped silently after a day: tell the operator.
8. **Stop rule alert:** when spend reaches the business's figure with fewer qualified leads than
   its minimum, email you and the business once. Ads keep running until a person pauses them.

## What the business enters

| Input | Used for |
|---|---|
| Where it sells: a map point and radius in km | Ad targeting |
| Country, currency, timezone | No Australian defaults |
| Language of ads and follow-up | Ad writing and checks |
| What to ask a lead, and which answers make a good one | Lead form and scoring (replaces the pack file) |
| Extra phrases its ads must never use | Added to a built-in list that always applies |
| What "qualified" means | Success measure |
| How it follows up: phone, WhatsApp or email | Lead form fields and consent wording |
| Monthly budget, and whether it includes tax | Signed limits |
| When to pause and review | Stop rule |

## Order

1. Done: the work is committed and pushed on the `claude-brain` branch. Not merged into `main`.
2. **Client prerequisites** (they have lead times, so start now): written agreement with the terms
   above, a dedicated ad account (every stop pauses every campaign in it), app in their business
   portfolio, permissions, lead form terms, payment method, dataset. Connecting starts a 3-day
   warm-up. Check early that standard access allows lead retrieval and ad writes; if not, the
   pilot waits on App Review.
3. Done 2027-01-01: the eight items above are built. No new Reel Studio features until the pilot runs.
4. **Full loop trial:** the real model on the pretend account, with the client's brief and inputs,
   from setup to a second round. Read every pick and reason. Would you publish 8 of 10 ads
   (`apps.preview_ads` prints them)? Stays under the US$10 AI budget per business.
5. **Walk the client journey** in a browser, desktop and phone width, and fix what blocks.
6. **Live test stage A** (read only), [LIVE_TEST.md](LIVE_TEST.md).
7. **Always-on server:** bring up the compose file, restore one backup as a drill, vault key file
   readable only by the service user and not in the backups (try one rotation). An outside
   monitor is pinged by the worker and watchdog.
8. **Stages B to D** on that server, then the pilot with Claude supervised (stage F, first half).
   Each stage needs the owner's approval.

## Alongside the build

- **One small lead ad made by hand** in Ads Manager, on your own money and clicks, to learn what a
  lead costs and what "qualified" means before the app spends anything.
- **Your server prerequisites**, which have waiting time: a server, a domain name for HTTPS, an
  email sending account, and a backup place off the server.

## Tell the client

Until the ad account is switched on for Claude, its recommendations are advice only: nothing
applies them. Posting to their Page has never run against real Meta: try one post on a test Page
first.

## Raised by the second review, not yet decided

A second reviewer read the plan against the code on 2026-12-31. These are its points; nothing
here is agreed yet.

1. **No phone number on the lead form.** Decided: add it (build item 4).
2. **Ads target whole countries only.** Decided: add city or area targeting (build item 5).
3. **Nobody is told when a lead arrives.** Decided: email the business (build item 6). Still to
   name: who there calls leads, sets their CRM stage and makes the daily supervised clicks.
4. **The stop rule is checked by hand,** and the monthly cap follows the calendar month, so a
   mid-month start can spend more than the figure in 30 days. The reviewer's estimate (not
   checked): the largest daily budget is about ₹690, reaching ₹12,700 around day 18.
5. **Run the trial on a throwaway tenant.** The brain's past turns and the CRM would otherwise
   carry pretend results into the real account.
6. **India defaults:** set currency INR, timezone Asia/Kolkata and country IN at onboarding (the
   screens pre-fill AUD and AU), rupee values in the pack and in live test stage D, and ask which
   language the ads are in.
7. **Demand is tested last.** It suggests one small lead ad made by hand in Ads Manager while the
   client prerequisites are pending, to learn what a lead costs and what "qualified" means.
8. **Agree the whole pilot up front:** how long, how much in total, and who pays after month one.
   About 30 qualified leads at the stop rule's rate would take roughly 3 to 4 months.

## Review of 2027-01-01

Decided: test demand by hand while building; scope held; items 7 and 8 added; consent recorded and
shown; pin plus radius; banned phrases built in plus the business's own. Not in this pilot: city
search by name, automatic pausing at the stop rule, new editing features.

Already there to reuse: `notify.send` and its told-once record (items 6, 8), the read-back check
that compares targeting (item 5), `compliance.check_form` for business-written questions (item 1),
the lead backfill (item 6).

```
business settings (new) --> signed limits --> launch --> Meta (pin + radius, phone question)
        |                                                   |
        v                                                   v
  ad writing + banned phrases              webhook / backfill --> CRM lead + consent per channel
                                                                   |
  sync (spend) + qualified leads --> stop rule alert               v
  brain turns --3 failures--> failure email          new-lead email
                         all mail --> mail server accepted? yes: record told / no: retry, alert
```

| What can go wrong | What must happen | Test |
|---|---|---|
| Mail server down or not set up | Not recorded as told; retried; operator told; server will not start unconfigured | yes |
| No contact address | Nothing recorded; shows on the setup page | yes |
| Same lead by webhook and backfill | One email | yes |
| Phone given, box unticked | Lead marked "Did not agree to calls" | yes |
| Map point swapped or out of range | Rejected, or caught by the person checking the map link | yes (range) |
| Meta changes or drops the radius | Read-back differs, launch stops | yes |
| Nobody marks leads qualified | Stop alert still fires at the spend figure | yes |
| Spend not synced | Alert is late: the monthly cap and watchdog still apply | yes |

Rollback: the work stays on `claude-brain`; database changes must only add columns or tables.

A second opinion from another AI was not run: it would send the project to an outside service.
Engineering review (`/plan-eng-review`) has not been done.

## Before a second client

Move the vault keys to a managed key service.

## GSTACK REVIEW REPORT

| Review | Trigger | Why | Runs | Status | Findings |
|--------|---------|-----|------|--------|----------|
| CEO Review | `/plan-ceo-review` | Scope & strategy | 3 | CLEAR | hold scope, 1 critical gap, now in build item 7 |
| Codex Review | `/codex review` | Independent 2nd opinion | 0 | not run | - |
| Eng Review | `/plan-eng-review` | Architecture & tests (required) | 0 | not run | - |
| Design Review | `/plan-design-review` | UI/UX gaps | 0 | not run | - |

**VERDICT:** CEO review cleared. Engineering review not done.

NO UNRESOLVED DECISIONS
