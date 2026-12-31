# Pilot plan: prove it first

Agreed in the CEO review of 2026-12-29 and reviewed again on 2026-12-31 (scope held: no new
features beyond what the pilot needs). Nothing below has been run against real Meta or the real
model. One business has agreed to be the pilot. The wider goal is in [VISION.md](VISION.md).

## Agreed terms

| | |
|---|---|
| Success measure | Cost per qualified lead. No past numbers, so the first weeks measure a starting point. |
| Budget | ₹30,000 a month **including 18% GST** (a test figure). Sign limits of about ₹25,400 before tax. Check the tax on the client's Meta billing page. |
| Stop rule | Pause and review when ₹12,700 is spent with fewer than 5 qualified leads. |
| Claude's mode | **Supervised**, after live test stages A to D. It picks and drafts; anything public or that spends waits for a click. Autopilot is a later decision. |

Still open:

- The business has to define "qualified" in writing before the first ad.
- Who pays the ad spend and the service.
- How long to measure (suggested: until about 30 qualified leads).

With no target cost per lead, nothing is paused or raised because of what a lead costs. Someone
has to watch for ads that spend without getting leads.

## To build first

1. **The business enters its own settings in the app** (decided 2026-12-31: nothing specific to
   one business lives in a file or in code). See "What the business enters" below. This replaces
   the earlier choice of a hand-written industry pack, and is new work beyond the held scope.
2. **Failure email:** after 3 failed brain turns in a row, one email a day to the operator, saying
   when the AI budget is used up. With a test. Today a failed turn shows only on the Claude page.
3. **Production compose file** for one server: API, web, worker, scheduler, watchdog, Reel Studio,
   database, queue and file store, all restarting by themselves, with HTTPS and a backup job.
4. **Phone number on the lead form**, with consent wording that covers calls and WhatsApp: the
   business follows up by phone or WhatsApp. Needed before live test stage C.
5. **City or area targeting**, from the business's input: the pilot sells in one city or area,
   and ads can target only whole countries today. Needed before live test stage C.
6. **New-lead email to the business**, one per lead, linking to the lead in the app and carrying
   no personal details. Needed before live test stage C.

## What the business enters

| Input | Used for |
|---|---|
| Where it sells: city or area, and how far around | Ad targeting |
| Country, currency, timezone | No Australian defaults |
| Language of ads and follow-up | Ad writing and checks |
| What to ask a lead, and which answers make a good one | Lead form and scoring (replaces the pack file) |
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
3. **Build** the six items above.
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

## Before a second client

Move the vault keys to a managed key service.
