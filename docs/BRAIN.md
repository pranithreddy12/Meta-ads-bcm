# Plan: Claude as the brain

Status: **all four stages are built, tried with made-up replies only. Stage 4 is switched off.**
Goal: [VISION.md](VISION.md).

## The idea

Today timers decide when each step runs, and Claude is asked for one piece at a time. Instead,
Claude looks at the whole business and picks the next step. **Claude chooses; code offers the
choices, checks them and carries them out.**

## One turn

1. **Wake.** Something finished (setup, upload, plan, ads made, fresh figures, a result), the
   owner wrote a note, a date Claude asked for arrived, or a day passed. A turn that
   failed is tried again after 4 hours. At most 6 turns a day.
2. **Look.** Code puts together: business facts and the owner's notes, the chosen plan, content
   waiting, the account's figures, past results, its last 15 turns with what was refused and why
   and what it asked the owner, and the signed limits. Single ads reach it only through the
   weekly check's advice. No lead's personal details.
3. **Menu.** Code lists only the steps possible right now. A step that is not listed cannot be
   chosen, so there is no free-form action.
4. **Pick.** Claude picks one step, says why in plain words, and may say when to look again.
5. **Check.** The mode (below) and the policy engine decide: run now, wait for the owner, or
   refuse with the reason.
6. **Record.** The turn is saved. The next turn sees it, and the owner can read it.

## The menu

| Step | Code that already does it |
|---|---|
| Research the market | `research.request` |
| Make the month's plan, and choose an option | `strategy.request`, `strategy.choose` |
| Ask the owner for something (a clip, a photo, a missing number) | new, small |
| Write posts, write ads, edit a reel | `posts`, `generate`, `reels` |
| Publish a post, launch ads | `posts`, `launch` |
| Check how ads did | `advise.request` |
| Pause, raise, cut or move budget, replace tired ads | `act.start` |
| Wait | none |

How many ads a step may make comes from the budget, worked out by code.

## What it remembers

One new table, `brain_turns`: when, why it woke, the step, the reason, and what happened.
Business facts, notes and test results stay where they are now. A summary of which kinds of ad
won, built from the test results, is added to what Claude reads.

## How much it does without you

The three existing modes, per business:

| Mode | Behaviour |
|---|---|
| shadow | Claude picks and explains. Nothing runs. |
| supervised | Thinking and drafting run. Anything public or that spends waits for a click. |
| autopilot | Runs within the signed limits. |

**To decide:** in autopilot, do first launch, posts, reels and new ads still wait? Recommended:
the owner approves the limits and the first ads, then everything runs. Until decided, they wait.

## What stays fixed

- Signed daily, weekly and monthly limits, the policy engine, spend caps, "Pause everything".
- Ad text checks and rejection handling.
- The jobs that fetch figures, apply changes, reconcile and watch health.
- If Claude is off, fails or reaches its AI budget, nothing new starts. The protective rules
  still pause and cut.

## What changes

- The `monthly_plan`, `weekly_advice` and `rounds` timers are replaced by the brain.
- The daily rules keep **pausing and cutting**, but no longer raise budgets: only the brain does,
  so two things never pull a budget in opposite directions.

## Stages

Each stage is finished and tried before the next.

1. **Brain that only talks.** Turns, menu, record, a page listing what it chose and why, and a
   "Think now" button. Nothing is carried out. *Done when* you agree with its choices.
2. **Brain that acts, pretend account.** Steps run according to the mode; the three timers go.
   *Done when* one business goes from setup to a second round of ads with no step run by hand
   beyond the approvals the mode asks for.
3. **Fewer approvals**, as decided above.
4. **Real account.** Actions on a real ad account are locked in code today. Unlocked only after
   [LIVE_TEST.md](LIVE_TEST.md) passes.

## Stage 2 as built

- Claude acts for a business only with AI on, a pretend (or no) ad account, and the mode above
  shadow. The mode is the lower of the owner's signed one and the operator's (`apps.set_mode`).
- Every other business keeps the three timers and the daily raises, so it loses nothing.
- Choosing a plan and carrying out advice wait in supervised. Advice Claude is not sure of waits
  even in autopilot.
- Launching, publishing and videos always wait. A video also needs the owner to confirm its facts.
- The click is made on the existing page; the brain's page links to it.
- Not yet shown: one business going from setup to a second round in a single run.

## Stage 3 as built

The open question was not answered, so the recommended option was built. Say if it should differ.

- Autopilot, after the owner has launched ads themselves once: Claude also launches ready ads,
  approves its own posts, approves finished videos and runs a round's new ads.
- A new campaign gets only what the signed daily limit leaves, and no more than the chosen plan.
- Still the owner's, always: the limits, the first launch, starting a video (they confirm what it
  says), a new offer or form, and a higher limit.
- The risk taken: an ad or post with a wrong claim or a poor video can go out unseen. The claim
  checks catch some of that, not all.

## Stage 4 as built

- A real ad account is acted on only if it is named in `META_CLAUDE_AD_ACCOUNTS`, on top of the
  two live switches. It is empty by default. Fill it only after stages A to D of
  [LIVE_TEST.md](LIVE_TEST.md) pass; stage F there is how to turn it on.
- A launch approved on the pretend account earns no trust on a real one.
- Nothing here has run against real Meta.

## Cost and risk

- A turn is one model call, about US$0.05 (estimate, not measured): about US$1.50 a month at one
  a day, more on busy days. It comes out of the same US$10 per business as writing ads.
- Claude can choose badly within the limits and waste money up to those limits. Stage 1 is where
  you find out how good its choices are.
- Notes and web findings are material to weigh, never instructions to the brain.

## Not in this plan

Upload tags, filming idea lists, more ad formats, Meta App Review.
