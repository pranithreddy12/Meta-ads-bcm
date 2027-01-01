# Meta setup

Nothing here is needed to develop: everything runs against the simulator. Menu names and
requirements change, so check each step against Meta's current pages before doing it.
See DESIGN.md section 13.

## Start now: Business Verification (can delay phase 9)
- [ ] Decide the exact legal business name
- [ ] Have registration papers that match it exactly (in India, e.g. Udyam or GST)
- [ ] Have a business website, business email and phone under that name
- [ ] Create or check your Meta business portfolio, with two-factor authentication on
- [ ] Submit Business Verification

## Pilot (needed by phase 2)
- [ ] App owned by the pilot client's business portfolio
- [ ] Ad account id, Page and dataset for Workforce Ignite
- [ ] A public HTTPS URL for lead webhooks

## Phase 2 gate: a real test lead contacted in under 2 minutes
Check each step against Meta's current pages. Docs used (read 2026-12-24): Graph API
webhooks getting-started and "webhooks for leadgen"; lead ads retrieving and create.

1. [ ] Meta app in the pilot client's business portfolio. Permissions: `leads_retrieval`,
   `pages_manage_metadata`, `pages_show_list`, `pages_read_engagement`, `pages_manage_ads`,
   `ads_management`, and `pages_manage_posts` if the client's Page is posted to.
2. [ ] Run the API and worker on a public HTTPS URL. Set `PUBLIC_URL`, `META_APP_SECRET`,
   `META_VERIFY_TOKEN`, `UNSUBSCRIBE_SECRET`, the vault keys and the SMTP settings,
   `EMAIL_MODE=smtp`, `META_LIVE_READ=1`, `META_LIVE_ALLOWED_AD_ACCOUNTS=<ad account id>`.
   This is not a development machine (decision 5).
3. [ ] App dashboard, Webhooks, Page: callback `<PUBLIC_URL>/webhooks/meta`, your verify
   token, subscribe to `leadgen`.
4. [ ] Subscribe the Page: `POST /{page-id}/subscribed_apps?subscribed_fields=leadgen` with a
   Page access token (use Graph API Explorer; do not paste tokens into shell history).
5. [ ] Lead form with a consent checkbox. Note its `checkbox_key` and exact wording.
6. [ ] Sign up, create the tenant, install `meta_ads` and `followup`, set the legal name and
   the brain facts `offer`, `booking_link`, `contact_email`, and save Business settings.
7. [ ] `uv run python -m apps.connect_meta TENANT PAGE AD_ACCOUNT CHECKBOX_KEY "CONSENT TEXT" DATASET`
8. [ ] Send a test lead with Meta's lead ads testing tool, using your own email.
9. [ ] Measure (as database admin):

```sql
SELECT l.created_at AS lead_in, m.sent_at, m.sent_at - l.created_at AS took, m.status
  FROM leads l JOIN conversations c ON c.lead_id = l.id
  JOIN messages m ON m.conversation_id = c.id ORDER BY l.created_at DESC LIMIT 5;
```
`lead_in` is when we stored the lead; also compare with the time you pressed submit.

To confirm from the first real lead: the signature check passes (HMAC-SHA256 is our reading of
the docs), and the form's field names (`full_name`, `email` or `work_email`, `phone_number`).

## Phase 3 gate (after the phase 2 setup)
Numbers match Ads Manager:
1. [ ] With `META_LIVE_READ=1`, wait for the insights job (3 hours) with ads running.
2. [ ] Compare 7 day spend and impressions per ad with Ads Manager (same date range, account
   timezone). If spend or daily budget is off by 100x, our unit assumption is wrong.
   Compare `clicks` and `leads` in `account_spend` with Link clicks and Leads too: the action
   names are unverified.

Watchdog drill, on the pilot account with a small test campaign:
1. [ ] App permission `ads_management`; the token's user can manage the ad account.
2. [ ] Sign a mandate with `watchdog_may_pause` true and a daily cap just above today's spend,
   or press "Pause everything".
3. [ ] Set `META_LIVE_WRITE=1` for the watchdog process only. Start it.
4. [ ] Within 15 minutes of the cap being reached the campaign shows paused in Ads Manager, and
   the dashboard activity lists it. Note how long it took and how far spend overshot.
5. [ ] Set `META_LIVE_WRITE=0` again if the drill is over.

## Phase 4 gate (no Meta account needed)
You would publish 8 of 10 ads unedited.
1. [ ] Sign in to the Anthropic API (see README).
2. [ ] Copy `briefs/example.yaml` to `briefs/mine.yaml`; fill in only true statements and proof.
3. [ ] `python -m apps.preview_ads briefs/mine.yaml review.html`, open the file, count the ads
   you would publish as they are. Note what was wrong with the rest.
4. [ ] Read the `block` reasons too: a good ad blocked means a rule is too strict.

## Before the first live launch

1. The token needs `ads_management`, `pages_manage_ads`, `pages_read_engagement`,
   `pages_show_list`. The person or system user needs the ADVERTISE task on the Page.
2. Accept the lead ads terms for the Page in Meta, and set a payment method.
3. In `.env`: `META_LIVE_READ=1`, `META_LIVE_WRITE=1`,
   `META_LIVE_ALLOWED_AD_ACCOUNTS=act_...` (a test account first).
4. Confirm the `privacy_url` and `booking_link` facts (https). Mandate locations are two-letter
   country codes.
5. Launch with a small daily budget, then pause it in Ads Manager and check that the
   reconciler reports it within 15 minutes.

## Before the first launch

Preflight blocks until these hold: the Page is published, its lead ad terms are accepted, the
ad account has a payment method, the token has every permission above, and one test lead
(Meta's Lead Ads testing tool) has reached the CRM and been answered.

## Self-serve "Connect Facebook"
Needs, in the Meta app dashboard: Facebook Login for Business, a configuration with
"System-user access token" and the permissions above, and `<WEB_URL>/connected` as a valid
redirect. Set `META_APP_ID`, `META_APP_SECRET`, `META_LOGIN_CONFIG_ID`, `WEB_URL` and
`META_LIVE_READ=1`. Using it for clients outside your business needs App Review (phase 9).

## Reading Page messages
The Posts screen can show the Page's latest Messenger conversations. It needs `pages_messaging`
with `pages_manage_metadata` and `pages_read_engagement`, on a token of a person with the
MESSAGING task on the Page, and Advanced Access for people outside your app. `pages_messaging` is
not in the App Review request (`APP_REVIEW.md`): add it, with its own recording, before clients
use this. Nothing is stored and nothing replies.
