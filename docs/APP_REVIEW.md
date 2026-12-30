# App Review pack (phase 9)

From Meta's App Review, submission guide, permissions, authorization, data deletion and basic
settings pages, read 2026-12-24. Nothing here has been submitted. Recheck the pages before you do.

## Order
1. Business Verification (see META_SETUP). Without it the app cannot use data it does not own.
2. Put the API and web app on public HTTPS URLs.
3. Pass LIVE_TEST stages A to D on your own assets. The recordings need the real app doing real
   calls, and each stage needs your approval first.
4. App settings (below), then record, then submit.

## App settings (App Dashboard, Settings, Basic)
| Field | Value |
|---|---|
| Display name | Your product's name; no "Facebook" or "FB" |
| App icon | 1024x1024, no Meta logos |
| Privacy Policy URL | `<WEB_URL>/privacy` |
| Terms of Service URL | `<WEB_URL>/terms` |
| User data deletion | Callback URL `<PUBLIC_URL>/meta/data-deletion` (instructions: `<WEB_URL>/data-deletion`) |
| Category, contact email, app purpose | Purpose: "Clients" |

Set `LEGAL_NAME` and `CONTACT_EMAIL` for the web app. **The three legal pages are drafts written
from what the code does. Have them checked before you rely on them**, especially for Australian
privacy law and the law where you are.

## Permissions to request
Ask only for what a recording shows. "Dependency" rows come from Meta's permissions page; that
part of the page was only read as a summary, so confirm each before adding it.

| Permission | What this app does with it | Recording |
|---|---|---|
| `ads_management` | Creates campaigns, ad sets, creatives and ads within the client's signed limits; pauses them and changes budgets | 3, 4 |
| `pages_manage_ads` | Creates lead forms and ads for the client's Page | 3 |
| `pages_manage_posts` | Publishes the posts the client wrote or approved to their Page. Needs its own recording of the Posts screen | new |
| `leads_retrieval` | Reads leads from the client's lead forms to follow up | 5 |
| `pages_show_list` | Lists the Pages the client granted, so they choose one | 1 |
| `pages_manage_metadata` | Subscribes the chosen Page so new leads arrive at once | 1 |
| `pages_read_engagement` | Dependency of the above; reads Page details before a launch | 1 |
| `ads_read` (dependency) | Reads ad results for the client's dashboard | 4 |
| `business_management` (dependency) | Listed as a dependency of `leads_retrieval`; no direct use | 5 |

If you add `ads_read` and `business_management`, add them to the Login for Business
configuration too.

Also request **Marketing API Access Tier, full access**. It needs at least 500 successful
Marketing API calls in the last 15 days with under 15% errors. That should come from real use of
your own and the pilot's accounts. The default tier is "for development only".

Each permission also needs at least one successful real call within 30 days before submitting.

## Use descriptions (paste, one per permission; edit to stay true)
- **ads_management:** Our clients are small B2B businesses without a media buyer. After a client
  signs spending limits, Autopilot creates their lead ad campaign, and pauses or adjusts it when
  results call for it. For example, a care software company approves five ads, and we create them
  in its own ad account.
- **pages_manage_ads:** A lead ad runs from the client's Page with a lead form on that Page. We
  create the form, with the client's consent wording and privacy link, and the ad.
- **leads_retrieval:** When someone submits the client's lead form, we read that lead so the
  client's follow-up email goes out within minutes and the lead appears in their list.
- **pages_show_list:** During setup the client logs in and picks which of their Pages to connect.
- **pages_manage_metadata:** We subscribe the chosen Page to the leadgen webhook.
- **pages_read_engagement:** We check the chosen Page is published before launching, and it is
  required by the permissions above.
- **ads_read:** The client's dashboard shows spend, impressions, reach, clicks and leads.
- **business_management:** Required as a dependency of leads_retrieval. The client's own business
  grants its ad account and Page; we do not change business assets.

## Screen recordings
1080p or better, screen width 1440 or less, English, large cursor, mouse not keyboard, no audio,
app window only, captions where a step is not obvious.

1. **Connect:** sign in, Set up, "Log in with Facebook", grant every permission, pick the Page and
   ad account, Connect, show the "new leads" message.
2. **Limits:** set budget, sign the spending limits, Start.
3. **Create:** Ads, approve a claim, "Make new ads", Launch with a budget, show it live, then show
   the same campaign, form and ad in Ads Manager.
4. **Results:** Dashboard: spend, impressions, reach, clicks, leads; then "Pause everything".
5. **Leads:** submit the form with Meta's lead ads testing tool, show the lead under Leads and the
   follow-up email, set its stage.

Numbers will be zero until an ad has delivered. Run one small-budget ad first (stage D).

## How Meta's reviewer gets in
Fill in the submission with a URL and a **dedicated test account** (never your own Facebook
login): a Clerk user owning a demo business already connected to a test Page and ad account, with
steps matching the recordings. Keep that account's ad account in the live allow-list, with a
small signed cap, for the review week.

## Data handling answers (check each is true when you submit)
- Data from Meta: campaigns and results, lead form answers, an access token (encrypted).
- Processors: hosting, Clerk (sign-in), your SMTP provider, Anthropic (business text and ad
  wording only, no lead data).
- Deletion: within 30 days of a request; the callback records requests in the operator console.
- Data Use Checkup comes yearly once you have advanced access.

## Data deletion requests
Meta sends only an app-scoped user id, and we store no Facebook profile, so matching one to a
client is manual. In `/operator`: find whether that person connected a business (ask them or
Meta's record), delete what applies, then "Mark done". To delete a whole business on request, use
"Delete" on its row in `/operator` (or its owner calls `DELETE /tenants/{id}`). Both remove its
files. If we ever launched ads for it, they must be paused first: we try and read back, and refuse
unless Meta confirms or you have checked Ads Manager yourself.

No deauthorize callback is built: none of the pages read documents one.

## Clients 2 and 3 (yours to do)
For each: agreement signed, plan set in `/operator`, they follow Set up, you add their ad account
to `META_LIVE_ALLOWED_AD_ACCOUNTS`, they send a test lead, then Start. Before App Review passes,
this works only for businesses whose assets your own Business can access.

## Not verified
Whether Meta accepts these pages, descriptions or recordings; the `signed_request` check against
a real request from Meta; reach and clicks against a real account.
