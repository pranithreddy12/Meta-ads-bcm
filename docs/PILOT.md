# Pilot plan: prove it first

Agreed in the CEO review of 2026-12-29 (scope held: no new features). Nothing below has been run.
Since then, a notes box, plans without business numbers and an optional target cost per lead were
added on 2026-12-30. One business has agreed to be the pilot. The wider goal is in
[VISION.md](VISION.md).

## Fill in before anything else

| | |
|---|---|
| Success measure (leads, cost per lead) | Cost per qualified lead. No past numbers, so the first weeks measure a starting point. The business still has to define "qualified". |
| Stop rule | Suggested, not confirmed: pause and review if ₹15,000 is spent with fewer than 5 qualified leads. |
| Ad budget and length | ₹30,000 a month (a test figure; the business enters its own). Suggested, not confirmed: measure until about 30 qualified leads. |
| Who pays the ad spend and the service | |

With no target cost per lead, nothing is paused or raised because of what a lead costs. Someone
has to watch for ads that spend without getting leads.

## Order

1. **Make the work committable.** Live posting is built (docs/DECISIONS.md). Still to test: the
   AI writing job and owner-only access on the posting routes.
2. **One commit on a new branch**, tests green. Not pushed without a yes.
3. **Client prerequisites** (they have lead times): written agreement, a dedicated ad account
   (every stop pauses every campaign in it), app in their business portfolio, permissions, lead
   form terms, payment method, dataset. Connecting starts a 3-day warm-up. Check early that
   standard access allows lead retrieval and ad writes; if not, the pilot waits on App Review.
4. **Ad quality:** would you publish 8 of 10 ads written from the client's real brief
   (`apps.preview_ads`)? The simulated-advice test (up to US$30) waits.
5. **Walk the client journey** in a browser, desktop and phone width, and fix what blocks.
6. **Live test stage A** (read only), [LIVE_TEST.md](LIVE_TEST.md).
7. **Always-on server:** all processes restart by themselves, HTTPS, nightly database backup and
   one restore drill, vault key file readable only by the service user and not in the backups
   (try one rotation). An outside monitor is pinged by the worker and watchdog.
8. **Stages B to D** on that server, then the pilot. Each stage needs the owner's approval.

## Tell the client

On a real account the recommendations are advice only: nothing applies them. Posting to their
Page has never run against real Meta: try one post on a test Page first.

## Before a second client

Move the vault keys to a managed key service.
