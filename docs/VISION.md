# Vision: automated Meta ads for many businesses

Stated 2026-12-30. The goal is a packaged product a business joins by onboarding, where our
Claude AI runs the whole cycle and aims for the best result for that business.

## The loop

1. Understand the business; collect its information and keep its own memory of what it says.
2. Make a strategy and content ideas.
3. The business uploads raw content with tags the AI can read.
4. Reel Studio or the image tools turn it into postable content.
5. Post ads within the budget limits, as many ads and pieces of content as the budget supports.
6. After some time, fetch the analytics and check how each ad worked.
7. Repeat the cycle, recording which ad and which kind of ad worked best, and post accordingly.

The business enters its budget and details in the application itself.

Proposed rule, not yet confirmed: **Claude decides what to make and run; fixed code enforces the
signed spending limits.**

## Where the code is (2026-12-30)

| Step | Today | Missing |
|---|---|---|
| Onboard and understand | Setup, website reading, business facts, notes | Defaults assume Australian care software |
| Strategy and ideas | Monthly plan with message ideas, research | No "film this next" list |
| Upload with tags | Uploads work | No tags |
| Make content | Photo ads, edited reels | Reels need the owner's approval |
| Post within budget | Daily, weekly and monthly limits | A person starts the first launch and views new ads; budget does not set the ad count |
| Analyse | Fetched every 3 hours, weekly advice | Advice cannot act on a real ad account |
| Loop and remember winners | Tests one change at a time | No lasting record of which kind of ad wins |
| Many businesses | Each kept separate, with onboarding | Meta App Review; never run on a real server |

The biggest gap is the real ad account: the full cycle only closes in the simulator.

## Build order (proposed, not yet approved)

1. One real launch for the pilot business ([PILOT.md](PILOT.md)).
2. Let Claude act on the real account.
3. Remove the clicks that are not wanted.
4. Upload tags and filming ideas.
5. Remember which kinds of ad win, and set the ad count from the budget.

## Open question

How much should Claude do without the owner's click?

- After the first launch: the owner approves limits and first ads, then Claude runs within them.
- Owner checks content: budgets and pauses run alone; every new ad, post or video waits.
- No clicks: even the first ads go live unseen once limits are signed.

The trade-off in removing clicks: an ad with a wrong claim or a poor video can spend real money
before anyone sees it. The automatic checks catch some of that, not all.
