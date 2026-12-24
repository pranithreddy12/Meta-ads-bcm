# Automation Platform: Plan and Design (v2)

One platform, many automation products. A business onboards once, then switches on the products it needs. The first product is **Meta Ads Autopilot**.

This replaces v1. Main changes: a shared platform under many products, ads that run without approval of each action, and your existing FastAPI stack instead of an all-TypeScript one.

Labels: **[V]** = checked against a source on 24 Dec 2026 (section 17). **[A]** = my assumption or starting value, to be tuned with real data. Re-check every Meta detail in the live docs before coding.

---

## 1. What "fully automated" means here

The client approves **once**, by signing a mandate. After that the system works alone inside it.

| Fully automatic | Needs a human, and why |
|---|---|
| Reading the client's website and drafting their profile | Client confirms the facts (they are legally responsible for claims) |
| Strategy, offer angles, ad copy, images, lead forms | Client signs the mandate: budget, offers, allowed claims |
| Creating, launching and checking campaigns | Client logs in to Facebook and adds their own payment method |
| Pausing losers, scaling winners, refreshing creative | Client raises the budget cap |
| Capturing, scoring and following up leads | Client's team holds the sales call |
| Reporting, alerts, feeding results back to Meta | You handle account restrictions and appeals |

### Autopilot modes

| Mode | Behaviour | Used for |
|---|---|---|
| Shadow | Engine decides and logs, changes nothing | First run on any account with history |
| Supervised | Each change waits for one click | First 14 days of each new client [A] |
| Autopilot | Acts alone inside the mandate | After the promotion checks pass |

Promotion checks: tracking works, at least 10 leads processed correctly, no policy rejections open, and you have reviewed the decision log.

**Why not Autopilot from the first minute:** advertisers report restrictions after unsupervised agents made rapid bulk changes, and new accounts appear more exposed [V, user reports, not confirmed by Meta]. A client's disabled ad account can end the relationship.

---

## 2. Platform structure

```
                 ONBOARD ONCE
                      |
   ---------------- PLATFORM CORE ----------------
   Tenants | Business Brain | Connections vault
   CRM and inbox | Event bus | Policy engine
   Billing and metering | Audit | Operator console
   -----------------------------------------------
      |            |             |            |
   Meta Ads     Lead         WhatsApp      Voice
   Autopilot    Follow-up    Sales Agent   Receptionist   ...
```

Products never call each other. They publish and consume events. Example: Ads publishes `lead.created`; Follow-up, WhatsApp or Voice reacts to it.

### The product contract

Every product is a folder with the same parts, so adding one does not touch the core.

```yaml
key: meta_ads
version: 1
needs_connections: [meta_business]
needs_brain_fields: [offer, audience, locations, claims, brand_kit]
settings_schema: settings.py        # generates the settings form
publishes: [lead.created, campaign.launched, spend.recorded]
consumes: [lead.stage_changed, mandate.updated]
actions: actions.py                 # every action has a policy check
jobs: jobs.py
preflight: preflight.py             # must pass before switch-on
health: health.py                   # green / amber / red
meters: [managed_ad_spend, ai_cost]
```

**Test of success:** a second product ships without editing any file in `core/`.

---

## 3. Product catalogue

| # | Product | What it sells | Builds on |
|---|---|---|---|
| 1 | Meta Ads Autopilot | More leads without an agency | New |
| 2 | Lead Follow-up and Booking | No lead waits | LeadForge scoring and outbox |
| 3 | WhatsApp Sales Agent | Answers, qualifies and books in chat | Your WhatsApp agent work |
| 4 | Voice Receptionist | Answers and qualifies calls | Your voice work |
| 5 | Organic Content | Posts from the same brand kit | Content Studio |
| 6 | Review Collector | Asks happy customers for reviews | CRM events |

Products 1 and 2 ship together, because ads without follow-up waste the client's money.

**Rule: product 3 starts only when three clients are paying for 1 and 2.** Building six products before selling one is the biggest risk in this plan.

WhatsApp note: Meta offers Embedded Signup for onboarding many clients [V]. Business-initiated messages need approved templates. Meta also has separate terms and pricing for "AI Providers" on WhatsApp [V]; confirm which side of that definition this product falls on before building it.

---

## 4. Onboarding

Target: under 30 minutes of the client's time [A].

| Step | Client does | System does |
|---|---|---|
| 1 | Signs up, enters website | Reads the site, drafts the Business Brain |
| 2 | Corrects and confirms the draft | Locks facts and allowed claims |
| 3 | Connects Facebook, picks ad account, Page, dataset | Stores token, reads account history |
| 4 | Uploads logo and photos | Builds the brand kit |
| 5 | Sets goal, monthly budget, booking link, lead questions | Checks whether goal and budget fit (section 7) |
| 6 | Reads and signs the mandate | Runs preflight, then starts |

**Preflight (every item must pass)**
- Token valid, all permissions granted, correct asset roles
- Ad account active, payment method present, no open restriction
- Currency and timezone recorded
- Page published; lead-form terms accepted
- Privacy policy URL works
- Test lead travels from Meta to CRM to follow-up
- Special ad category decided
- Budget cap and Meta-side spend limit set

A failed item shows the client the exact fix, and onboarding resumes where it stopped.

### Business Brain (shared by all products)

Offer, prices, ideal customer, exclusions, locations, objections and answers, tone, brand kit, booking link, opening hours, and a **claims ledger**: each claim with its proof and who approved it. AI may only use claims in the ledger. It never invents reviews, numbers or customers.

### Niche packs

Data, not code: typical offers, ad angles, form questions, score rules, follow-up copy, banned phrases, special-category hints, starting cost-per-lead range. First pack: B2B software for Australian care providers (pilot: Workforce Ignite).

---

## 5. Meta Ads Autopilot: the loop

```
Plan -> Create -> Check -> Launch -> Measure -> Decide -> Act
  ^                                                         |
  ----------------- Learn (what worked) ---------------------
```

| Agent | Kind | Output |
|---|---|---|
| Strategist | AI | Campaign plan as strict JSON |
| Creative | AI plus templates | Copy variants, rendered images |
| Compliance | Rules plus AI | Pass, fix or block, with reasons |
| Launcher | Code only | Campaign objects in Meta |
| Analyst | Code only | Metrics and confidence |
| Optimiser | Rules only | Proposed actions |
| Policy engine | Code only | Allow or deny |
| Reporter | AI over fixed numbers | Plain-language summary |

**Key principle: AI writes and suggests; code decides and spends.** No AI model ever holds a Meta token or calls the Meta API. This makes money decisions testable, repeatable and explainable.

Why not Meta's own MCP server: it is made for people working with AI assistants, and serving other businesses needs its own reviewed permission [V]. We need fixed, testable behaviour, so we use the Marketing API directly. MCP can be added later as a chat feature.

---

## 6. Campaign design

**Default structure:** 1 campaign, 1 ad set, 4 to 6 ads [A]. Splitting small budgets starves each ad set of data.

| Setting | Value |
|---|---|
| Objective | `OUTCOME_LEADS` with instant forms |
| Budget | Campaign level |
| Audience | `advantage_audience` set explicitly to 1 or 0; location and minimum age are hard limits [V] |
| Placements | Automatic |
| Special ad category | Always sent, even when none [V]. Recruitment ads are EMPLOYMENT, which matters in the care sector |
| Creative features | Each one set explicitly; `product_extensions` set to OPT_OUT, since v27.0 may switch it on by default [V] |
| Naming | `{tenant}_{plan}_{version}_{uuid}`, used to find objects after a failure |

**Lead form:** higher-intent review step, work email enforced where suitable, phone verification by SMS as an option [V that these fields exist], 2 to 3 qualifying questions, consent text, privacy link. Company size is filtered by a form question, not by targeting.

**Creative**
- Images are rendered from HTML templates with the client's brand kit, photos and screenshots. Text in images is then always correct. AI-generated images are optional and off by default.
- Each batch tests different *ideas* (pain, result, proof, comparison, question), not small wording changes.
- Compliance blocks: claims not in the ledger, wording that implies personal attributes, before/after claims, banned words, unreadable text, wrong image size, dead links.

**Launch sequence:** create everything PAUSED, read it back, compare with the plan, check caps, then activate. Any mismatch stops the launch and alerts the operator.

---

## 7. Budget logic

An ad set generally needs about 50 results in 7 days to leave Meta's learning phase [V].

```
daily budget to leave learning = 50 x cost per lead / 7
```

| Cost per lead | Daily | Per 30 days |
|---|---|---|
| A$20 | A$143 | A$4,286 |
| A$40 | A$286 | A$8,571 |
| A$60 | A$429 | A$12,857 |

Onboarding shows the client one of three results:
- **Fits:** budget supports the goal
- **Slow:** will run, but learning is limited, so results vary more
- **Refuse:** the goal cannot be reached on this budget; change one of them

Never promise a number of clients. Promise the process, the speed of response and the reporting.

---

## 8. Optimisation rules

T = target cost per lead. All numbers are starting values [A], stored per tenant and tuned later.

| Rule | Condition | Action |
|---|---|---|
| Hard stop | Any cap reached, tracking broken, or landing/form error | Pause at once |
| Dead ad | Spend of 3T with 0 leads | Pause ad |
| Weak ad | At least 5T spent and cost per lead over 2T | Pause ad, if 2 or more remain |
| Learning freeze | First 7 days or fewer than 50 leads | No edits except stops above |
| Scale up | 7-day cost per lead under 0.8T and qualified rate healthy | Budget +20%, at most every 72 hours |
| Scale down | 7-day cost per lead over 1.3T | Budget -20%, at most every 72 hours |
| Fatigue | Cost per lead up 30% over 7 days with rising frequency | New creative batch |
| Quality guard | Leads cheap but qualified rate halves | Do not scale; tighten the form |
| Anomaly | Spend today over 2x normal pace | Pause and alert |

Why 3T: if an ad were truly on target, 0 leads after spending 3T would happen only about 5% of the time (e^-3).

The 20% step follows common practice; Meta does not publish one exact threshold for what restarts learning.

**Optimise for customers, not cheap leads.** The engine ranks ads by cost per *qualified* lead as soon as there is enough data.

Every decision stores: rule, inputs, before, after, and a one-line reason the client can read.

---

## 9. Feeding results back to Meta

Send every stage, including the raw lead, through the Conversions API with `lead_id`, `action_source: system_generated` and `event_source: crm` [V].

Optimising for lead quality has entry guidelines: about 250 leads a month, daily uploads, and a target stage reached within 28 days by 1% to 40% of leads [V]. Most small clients start below this. So:

1. Send events from day one.
2. Optimise for plain leads at first.
3. Switch the goal automatically once the account qualifies, using "qualified" rather than "won", as it happens sooner.

There are signs that Meta is renaming this goal, so check the current name before building.

---

## 10. Keeping client accounts safe

| Risk | Protection |
|---|---|
| Looks like a bot | Official API only. Never browser automation |
| New account restricted | Warm-up: read-only for 3 days, one campaign, no bulk creation [A] |
| Too many writes | One write queue per account, spaced out, max 10 writes a day outside launch [A] |
| Retry storms | Create calls are never blindly retried: look the object up by name first. Stop after 3 errors |
| Rate limits | Read usage headers, slow down at 75% |
| Policy rejection | Fix once and resubmit; second rejection goes to the operator |
| Account restricted | Freeze all writes, alert operator, tell client. Never create a new account to get around it |
| One client's problem spreading | Each client uses their own portfolio, ad account and payment method |
| Runaway spend | Three layers: our cap, a Meta-side spend limit, and an independent watchdog |

The **watchdog** is a separate small process that only reads spend and pauses. It shares no code with the optimiser, so one bug cannot break both. Meta can spend above a daily budget on some days, so caps are tracked by week and month too.

---

## 11. Technical architecture

**Stack:** FastAPI, SQLAlchemy 2 async, Alembic, Celery, Redis, PostgreSQL, Next.js 15, S3-compatible storage, Clerk, Stripe or a local payment provider. Reuse from Content Studio and LeadForge: tenant scoping, LLM budget reservation, outbox sends, kill switch, idempotent webhooks, account deletion.

```
apps/web            Next.js client app and operator console
apps/api            FastAPI
apps/worker         Celery workers and scheduler
apps/watchdog       Independent spend guard
core/               tenants, brain, vault, crm, events, policy, billing, audit
products/meta_ads/  first product
products/followup/  second product
niches/             niche packs (YAML)
simulator/          fake Meta with realistic results
```

**Patterns**
- **Desired state:** the database holds what should exist; a reconciler makes Meta match and reports manual changes the client made in Ads Manager. It never silently overwrites those.
- **Transactional outbox** for events and sends.
- **Isolation:** `tenant_id` on every tenant table, row-level security, and 404 for other tenants' records.
- **Tokens:** Facebook Login for Business with business integration system user tokens, which belong to the client's business rather than one employee [V]. Encrypted per tenant with a managed key, never logged.
- **Untrusted text:** website content and lead answers are data, never instructions, in AI prompts. The website reader blocks internal network addresses.

### Main tables

| Area | Tables |
|---|---|
| Core | tenants, memberships, product_installs, mandates, connections, audit_log |
| Brain | brain_facts, claims, brand_assets, niche_pack_versions |
| CRM | contacts, leads, lead_stages, conversations, messages, consents, suppressions |
| Events | outbox, event_deliveries, dead_letters |
| Ads | ad_plans, creatives, compliance_checks, ad_objects (desired and actual), insights_daily, decisions, spend_ledger |
| Billing | subscriptions, usage_meters, ai_cost_ledger |

`mandates` is versioned and signed: monthly cap, daily cap, max change per step, allowed offers, locations, mode, start and end, signer, time. Every action stores the mandate version that allowed it.

### Schedules

| Job | Timing |
|---|---|
| Webhook lead fetch, score, first reply | Immediately; target under 2 minutes |
| Missed-lead backfill | Every 15 minutes |
| Watchdog spend check | Every 15 minutes |
| Insights sync | Every 3 hours |
| Optimiser | Once a day per tenant |
| Token and account health | Daily |
| Creative review | Weekly |
| Client report | Weekly, plus daily alerts if needed |

---

## 12. Screens

**Client:** onboarding, Home (spend, qualified leads, cost per qualified lead, bookings, "what Autopilot did this week"), Leads, Ads gallery, Activity log, Business Brain, Mandate and budget, Products, Billing. A **Pause everything** button is on every page.

**Operator (you):** all clients by health, stuck jobs, restrictions, decisions needing review, AI cost and margin per client, product and mode switches, global kill switch.

---

## 13. Legal and Meta approval

**Meta path**
1. Pilot runs in an app owned by the client's own business portfolio.
2. Register your business and complete Business Verification. In India, Udyam or GST papers are commonly accepted if the legal name matches exactly [V, secondary sources].
3. Build your product app. Request advanced access per permission through App Review, with a screencast of each in use.
4. Apply for the full Marketing API tier once the app has the call history it needs.

Meta retired the separate Access Verification step for tech providers in October 2026 [V]. App Review and data-handling duties remain.

**Permissions:** `ads_management`, `ads_read`, `leads_retrieval`, `pages_show_list`, `pages_read_engagement`, `pages_manage_metadata`, `pages_manage_ads`, `business_management` only if truly needed.

**Messages in Australia:** consent on record, sender identified by legal name, and an unsubscribe that is actioned within 5 working days [V]. The client stays responsible, so consent evidence is stored per lead. Branded SMS sender IDs must be registered [V].

**Contracts to have a lawyer check:** service terms, data processing terms, mandate wording, liability for ad spend and account restrictions.

---

## 14. Pricing (starting points to test) [A]

| Plan | Setup | Monthly | Includes |
|---|---|---|---|
| Pilot | US$500 | US$300 for 60 days | Ads plus follow-up, you supervise |
| Growth | US$1,000 | US$500 | Autopilot, one ad account |
| Scale | US$2,500 | US$1,000+ | More products or locations |

Ad spend is always paid by the client directly to Meta. General AI ad tools already sell cheaply, so do not compete as a tool. Sell a finished service for one niche, with follow-up and booking included.

Track per client: AI cost, message cost, your support hours. If support stays above 3 hours a month per client [A], fix the product before adding clients.

---

## 15. Build phases

| Phase | Build | Gate to continue |
|---|---|---|
| 0 | Repo, core skeleton, product contract, simulator | Dummy product installs with no core edits |
| 1 | Tenants, brain, vault, audit, policy engine, mandates | Isolation and policy tests pass |
| 2 | Lead capture, CRM, scoring, follow-up | Real test lead contacted in under 2 minutes |
| 3 | Insights, dashboard, watchdog, shadow optimiser | Numbers match Ads Manager; watchdog pauses in a drill |
| **Pilot A** | Workforce Ignite, ads made by hand | Client using it weekly |
| 4 | Strategist, creative, compliance | You would publish 8 of 10 ads unedited |
| 5 | Launcher and reconciler | Survives forced failures with no duplicate objects |
| 6 | Optimiser in supervised, then autopilot | 90 simulated days with no cap breach; 14 clean real days |
| 7 | CRM feedback to Meta | Events matched in Events Manager |
| 8 | Self-serve onboarding, billing, operator console | A new client goes live without code changes |
| 9 | App Review and clients 2 and 3 | Three paying clients |
| 10 | Third product | Ships with no core edits |

Prepare Business Verification during phase 0, because it can delay phase 9.

### Simulator

A fake Meta that returns realistic leads, delays, learning behaviour, fatigue, rejections, rate limits, timeouts after success, and restrictions. The autopilot must run 90 simulated days across 50 fake clients before touching real money.

---

## 16. Success measures and open decisions

**Measure:** time to first response, cost per qualified lead, share of leads qualified, bookings, spend-cap breaches (must be 0), duplicate Meta objects (must be 0), onboarding time, margin per client, client retention.

**Decisions needed**
1. Is your business registered, and under what exact legal name?
2. Workforce Ignite: monthly ad spend, ad account history, access.
3. Payment provider that supports your business in India and overseas clients.
4. Confirm the first niche.

---

## 17. Sources

- Lead forms for ads: https://developers.facebook.com/documentation/ads-commerce/marketing-api/guides/lead-ads/create
- Lead webhooks: https://developers.facebook.com/documentation/ads-commerce/marketing-api/guides/lead-ads/quickstart/webhooks-integration
- Page lead form fields: https://developers.facebook.com/docs/graph-api/reference/page/leadgen_forms/
- v27.0 changes: https://developers.facebook.com/documentation/ads-commerce/marketing-api/marketing-api-changelog/version27.0
- Advantage+ audience: https://developers.facebook.com/documentation/ads-commerce/marketing-api/audiences/reference/targeting-expansion/advantage-audience
- Special ad categories: https://developers.facebook.com/documentation/ads-commerce/marketing-api/audiences/special-ad-category
- Authorisation: https://developers.facebook.com/documentation/ads-commerce/marketing-api/get-started/authorization
- Facebook Login for Business: https://developers.facebook.com/documentation/facebook-login/facebook-login-for-business
- Conversion leads guidelines: https://developers.facebook.com/documentation/ads-commerce/conversions-api/conversion-leads-integration/faq
- CRM event payload: https://developers.facebook.com/documentation/ads-commerce/conversions-api/conversion-leads-integration/payload-specification
- Access Verification retired: https://developers.facebook.com/blog/post/2026/10/09/retiring-access-verification-for-tech-provider-apps/
- Meta ads MCP server: https://developers.facebook.com/blog/post/2026/07/16/meta-ads-mcp-server/
- WhatsApp partners: https://developers.facebook.com/documentation/business-messaging/whatsapp/solution-providers/overview/
- WhatsApp AI Provider pricing: https://developers.facebook.com/documentation/business-messaging/whatsapp/pricing/ai-providers
- Learning phase figure: https://ppc.land/meta-says-ad-sets-under-50-weekly-conversions-cost-28-more-per-purchase/
- Account restriction reports (vendor article): https://anry.io/blog/will-connecting-ai-get-my-ad-account-banned
- Australian spam rules: https://www.acma.gov.au/avoid-sending-spam
- Australian SMS sender IDs: https://business.gov.au/marketing-and-advertising/promoting-your-business-by-email-or-text-messages
- Verification for sole proprietors (secondary): https://singhamandeep.com/meta-business-verification-sole-proprietor/
