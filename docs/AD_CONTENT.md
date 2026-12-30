# Plan: ad content from client clips

Draft of 2026-12-29, not yet agreed. Nothing here is built unless marked "exists".

## Goal

A client uploads clips and photos. The system edits them into ads, the client approves, the ads
run inside the client's daily budget, and the results shape the next round.

```
upload ─► edit (Claude plans, Reel Studio renders) ─► claims check ─► client approves
   ▲                                                                      │
   │                                                          post or run within budget
   └── next round: new opening, headline or offer ◄── results (ads, posts, messages)
```

## Rules that do not change

- AI writes and suggests; code decides and spends.
- Nothing new reaches the public or spends money without the client's approval.
- Only facts from the speech, the form or the client's confirmed facts appear in an ad.
- A change in budget stays inside the signed mandate.

## What exists

| Part | State |
|---|---|
| Ad text, image ads, claims check, approval | Exists, simulator only |
| Launch within budget, pause and scale | Exists, simulator only |
| Spend, impressions, clicks, leads, frequency | Exists |
| Text posts to a Facebook Page | Exists, never run against real Meta |
| Client uploads of photos and clips (phase 1) | Exists |
| Ads using the client's photos, picked from the newest 9 (phase 2) | Exists, never tried with a real model |
| Reel as a Page post or a video ad (phase 5), tried against a stand-in for Meta only | Exists |
| Upload to approved reel (phase 4), with `REEL_URL` and `REEL_KEY` set | Exists |
| One-change rounds, video views and watch time, post reactions and comments (phase 6) | Exists; rounds on the simulator only, the rest never read from real Meta |
| Message conversations per ad, and reading recent Page messages (phase 7) | Exists, tried against stand-ins only; needs `pages_messaging` |
| Clip editing | Exists as Reel Studio (`Video-editing-claude-code/reel-studio`), not run from here |

Reel Studio takes one talking-head clip (6 to 90 s, with sound), a logo, up to 10 photos and a
form, and returns a 9:16 reel with captions. It handles real estate and, since phase 3, any other
business (`vertical: general`). It allows two changes per reel.

## Phases

Each phase ends in something you can try. Each needs the one before it.

| # | Build | Done when |
|---|---|---|
| 1 | **Uploads.** A client library for clips and photos, stored per client, with a rights confirmation. Deleted with the client. | A file uploaded by one client is visible to that client only |
| 2 | **Photo ads.** Claude looks at the photos, picks one and writes the text; the existing renderer and claims check do the rest. | An approved photo ad launches on the simulator |
| 3 | **Any business in Reel Studio.** A general business type beside real estate. | A non-property clip renders with no property wording |
| 4 | **Connect Reel Studio.** Send the clip and form to `POST /jobs`, poll, fetch the reel, run our claims check on its transcript and on-screen text, show it for approval. A flagged or failed job reaches the client and the operator. | Upload to approved reel without leaving this app |
| 5 | **Publish video.** Reels as Page posts, then as video ads (created paused, checked, then on). | One of each on a real test Page and ad account |
| 6 | **Results loop.** Add video views and watch time, and post reactions and comments. Each round changes one thing (opening, headline or offer) and compares it with the last. A new version waits for approval. | A second round that says what changed and why |
| 7 | **Messages.** Count and read Page messages as a result signal. Replying automatically is a separate decision. | Message counts appear beside each ad |

## Before building

| Question | Assumed until you say |
|---|---|
| Which clients first? | Any business (phase 3 is needed for care software) |
| Where does Reel Studio run? | Its own Linux server with Docker, 4 processors, 8 GB or more |
| Does the client approve every new version? | Yes |
| Does this come before the one-client pilot? | No: [PILOT.md](PILOT.md) goes first with image ads |

## Risks and unknowns

- Meta's video upload, video ad and video result fields have not been checked against its current
  documents. Check at the start of phase 5.
- Messages need more permissions and App Review. Start that early if phase 7 matters.
- A small daily budget gives few results, so "which version is better" can take weeks to answer.
- Reel Studio costs Claude calls and about 4 minutes of server time per reel (its own test), and
  its video library (Remotion) is free only for companies of up to 3 people.
- Clips show real people. The client confirms they have permission from everyone in them.

## Not in this plan

Instagram, TikTok, generated video or voices, automatic replies to messages.
