"use client";

import { SignInButton } from "@clerk/nextjs";
import { useParams } from "next/navigation";
import { useCallback, useEffect, useState, type FormEvent } from "react";
import { mapLink, type Area } from "../../../area";
import { useApi } from "../../../useApi";
import { useOwner } from "../role";

type State = {
  steps: { key: string; done: boolean }[];
  next: string | null;
  missing: string[];
  checks: { name: string; ok: boolean; fix: string }[];
};
type Fit = {
  result: "fits" | "slow" | "refuse" | "measure";
  daily_budget_minor: number;
  mandate: { daily_cap: number; weekly_cap: number; monthly_cap: number };
};
type Bill = {
  plan: string | null;
  currency: string;
  plans: Record<string, { setup: number; monthly: number }>;
  invoices: { item: string; amount_minor: number; due: string; status: string }[];
};
type Page = { id: string; name: string };

const TITLES: Record<string, string> = {
  business: "Your business",
  meta: "Connect Facebook",
  goal: "Goal and budget",
  mandate: "Sign your spending limits",
  start: "Start",
};
const FACTS: [string, string][] = [
  ["offer", "What the ads offer"],
  ["audience", "Who it is for"],
  ["locations", "Countries to advertise in (two letters)"],
  ["booking_link", "Booking link"],
  ["contact_email", "Contact email"],
  ["privacy_url", "Privacy policy link"],
];
const RESULTS = {
  fits: "This budget supports the goal.",
  slow: "It will run, but learning is limited, so results will vary more.",
  refuse: "This goal cannot be reached on this budget. Change one of them.",
  measure:
    "Your first weeks will show what a lead costs. Until you set a target, nothing is paused or raised for its cost. Your spending limits still apply.",
};

export default function Onboarding() {
  const { tenantId } = useParams<{ tenantId: string }>();
  const owner = useOwner();
  const { isLoaded, isSignedIn, call } = useApi();
  const base = `tenants/${encodeURIComponent(tenantId)}`;
  const [state, setState] = useState<State | null>(null);
  const [bill, setBill] = useState<Bill | null>(null);
  const [pages, setPages] = useState<Page[]>([]);
  const [fit, setFit] = useState<Fit | null>(null);
  const [offer, setOffer] = useState("");
  const [facts, setFacts] = useState<Record<string, unknown>>({});
  const [area, setArea] = useState<Area | null>(null);
  const [message, setMessage] = useState("");
  const [leadDelivery, setLeadDelivery] = useState("");

  const refresh = useCallback(async () => {
    const known = await call<{ key: string; value: unknown }[]>(`${base}/brain/facts`);
    setFacts(Object.fromEntries(known.map((f) => [f.key, f.value])));
    const settings = await call<{ area: Area | null } | null>(`${base}/business-settings`);
    setArea(settings?.area ?? null);
    setState(await call<State>(`${base}/onboarding`));
    setBill(await call<Bill>(`${base}/billing`));
  }, [base, call]);

  const run = useCallback(
    async (work: () => Promise<unknown>) => {
      setMessage("");
      try {
        await work();
        await refresh();
      } catch (e) {
        setMessage((e as Error).message);
      }
    },
    [refresh],
  );

  useEffect(() => {
    if (!isSignedIn) return;
    const query = new URLSearchParams(window.location.search);
    const code = query.get("code");
    void run(async () => {
      if (!code) return;
      window.history.replaceState(null, "", window.location.pathname);
      const reply = await call<{ pages: Page[] }>(`${base}/connect/meta`, "POST", {
        code,
        state: query.get("state"),
      });
      setPages(reply.pages);
    });
  }, [isSignedIn, base, call, run]);

  if (!isLoaded) return <p>Loading…</p>;
  if (!isSignedIn) return <SignInButton />;

  if (owner === false) return <p>Setup and billing are for the owner of this business.</p>;

  const money = (minor: number, currency?: string) =>
    currency
      ? new Intl.NumberFormat(undefined, { style: "currency", currency }).format(minor / 100)
      : (minor / 100).toFixed(2);

  const submit = (work: (form: FormData) => Promise<unknown>) =>
    (event: FormEvent<HTMLFormElement>) => {
      event.preventDefault();
      const form = new FormData(event.currentTarget);
      void run(() => work(form));
    };

  const business = submit(async (form) => {
    await call(`${base}/legal-name`, "PUT", { legal_name: form.get("legal_name") });
    for (const [key] of FACTS) {
      const value = String(form.get(key));
      await call(`${base}/brain/facts/${key}`, "PUT", {
        value: key === "locations" ? value.toUpperCase().split(/[\s,]+/).filter(Boolean) : value,
      });
    }
    await call(`${base}/brain/facts/brand_kit`, "PUT", {
      value: {
        name: String(form.get("legal_name")).slice(0, 40),
        background: form.get("background"),
        text: form.get("text_colour"),
        accent: form.get("accent"),
      },
    });
    if (!facts.niche_pack) window.location.assign(`/t/${tenantId}/settings`);
  });

  const finish = submit(async (form) => {
    const reply = await call<{ subscribed: boolean }>(`${base}/connect/meta/finish`, "POST", {
      page_id: form.get("page_id"),
      ad_account_id: form.get("ad_account_id"),
      dataset_id: form.get("dataset_id") || null,
    });
    setLeadDelivery(
      reply.subscribed
        ? "Connected. Your Page now sends us new leads at once."
        : "Connected. We check your Page for new leads every 15 minutes.",
    );
  });

  const goal = submit(async (form) => {
    const typed = String(form.get("cpl"));
    const cpl = typed ? Math.round(Number(typed) * 100) : null;
    const reply = await call<Fit>(`${base}/onboarding/budget`, "POST", {
      monthly_budget_minor: Math.round(Number(form.get("monthly")) * 100),
      tax_included_pct: Number(form.get("tax") || 0),
      target_cpl_minor: cpl,
    });
    setFit(reply);
    setOffer(String(form.get("offer")));
    if (reply.result === "refuse") return;
    await call(`${base}/meta-ads/settings`, "PUT", {
      target_cpl_minor: cpl,
      offer: form.get("offer"),
      locations: String(form.get("locations")).toUpperCase().split(/[\s,]+/).filter(Boolean),
    });
  });

  const sign = submit((form) => {
    const now = new Date();
    const end = new Date(now);
    end.setFullYear(end.getFullYear() + 1);
    return call(`${base}/mandates`, "POST", {
      accept: form.get("accept") === "on",
      signer_name: form.get("signer_name"),
      terms: {
        ...fit!.mandate,
        max_step_pct: 20,
        cooldown_hours: 72,
        offers: [offer],
        locations: String(form.get("locations")).toUpperCase().split(/[\s,]+/).filter(Boolean),
        area,
        mode: "supervised",
        watchdog_may_pause: true,
        starts_at: now.toISOString(),
        ends_at: end.toISOString(),
      },
    });
  });

  const fact = (key: string) => {
    const value = facts[key];
    return Array.isArray(value) ? value.join(", ") : String(value ?? "");
  };

  return (
    <main>
      <h1>Set up</h1>
      {message && <p role="alert">{message}</p>}
      {state && (
        <ol>
          {state.steps.map((s) => (
            <li key={s.key}>{TITLES[s.key]}: {s.done ? "done" : "to do"}</li>
          ))}
        </ol>
      )}

      {leadDelivery && <p role="status">{leadDelivery}</p>}

      {state?.next === "business" && (
        <form key={Object.keys(facts).length} onSubmit={business}>
          <p>
            Two parts: this form, then{" "}
            <a href={`/t/${tenantId}/settings`}>Business settings</a>, where you say who a good lead
            is, where you sell and how you follow up.
          </p>
          {state.missing.length > 0 && (
            <p>Still needed: {state.missing.join(", ").replace(/_/g, " ")}.</p>
          )}
          <label>Legal business name <input name="legal_name" required minLength={2} /></label>
          {FACTS.map(([key, label]) => (
            <label key={key}>
              {label}{" "}
              <input name={key} required defaultValue={fact(key)} />
            </label>
          ))}
          <label>Background colour <input name="background" type="color" defaultValue="#0b2545" /></label>
          <label>Text colour <input name="text_colour" type="color" defaultValue="#ffffff" /></label>
          <label>Accent colour <input name="accent" type="color" defaultValue="#13c4a3" /></label>
          <button>Save</button>
        </form>
      )}

      {state && (state.next === "meta" || state.steps.some((x) => x.key === "meta" && x.done)) && (
        <>
          <button
            onClick={() =>
              void run(async () => {
                const { url } = await call<{ url: string }>(`${base}/connect/meta`);
                window.location.assign(url);
              })
            }
          >
            {state.next === "meta" ? "Log in with Facebook" : "Reconnect Facebook"}
          </button>
          {pages.length > 0 && (
            <form onSubmit={finish}>
              <label>
                Page{" "}
                <select name="page_id">
                  {pages.map((p) => <option key={p.id} value={p.id}>{p.name || p.id}</option>)}
                </select>
              </label>
              <label>Ad account ID <input name="ad_account_id" required pattern="act_[0-9]+" placeholder="act_123" /></label>
              <label>Dataset ID (optional) <input name="dataset_id" pattern="[0-9]*" /></label>
              <button>Connect</button>
            </form>
          )}
        </>
      )}

      {(state?.next === "goal" || (state?.next === "mandate" && !fit)) && (
        <form onSubmit={goal}>
          <label>Monthly ad budget <input name="monthly" type="number" min="1" step="1" required /></label>
          <label>
            Does that budget have to cover a tax Meta adds on top, such as GST? Its rate in %, or
            leave empty <input name="tax" type="number" min="0" max="50" step="0.1" />
          </label>
          <label>Target cost per lead (leave empty if you do not know) <input name="cpl" type="number" min="1" step="0.01" /></label>
          <label>What the ads offer <input name="offer" required defaultValue={fact("offer")} /></label>
          <label>Countries (two letters) <input name="locations" required defaultValue={fact("locations")} /></label>
          <button>Check the fit</button>
        </form>
      )}
      {fit && <p role="status">{RESULTS[fit.result]}</p>}

      {state?.next === "mandate" && fit && (
        <form onSubmit={sign}>
          <p>
            Spending limits: {money(fit.mandate.daily_cap)} a day,{" "}
            {money(fit.mandate.weekly_cap)} a week, {money(fit.mandate.monthly_cap)} a month,
            before tax,
            paid by you to Meta. The daily ad budget would be about{" "}
            {money(fit.daily_budget_minor)}. Budgets change by at most 20% every 3 days, you
            approve changes, and our safety monitor may pause your ads. It runs for a year.
          </p>
          <label>Countries (two letters) <input name="locations" required defaultValue={fact("locations")} /></label>
          {area && (
            <p>
              Ads will show only within {area.radius_km} km of{" "}
              <a href={mapLink(area.latitude, area.longitude)} target="_blank" rel="noreferrer">
                this point
              </a>
              . Check it before you sign.
            </p>
          )}
          <label>Your full name <input name="signer_name" required /></label>
          <label><input type="checkbox" name="accept" required /> I accept these limits</label>
          <button>Sign</button>
        </form>
      )}

      {state?.next === "start" && (
        <>
          <p>Send a test lead from Meta first, and check that it gets a follow-up email.</p>
          <ul>
            {state.checks.filter((c) => !c.ok).map((c) => <li key={c.name}>{c.fix}</li>)}
          </ul>
          <button onClick={() => void run(() => call(`${base}/onboarding/start`, "POST"))}>
            Start
          </button>
        </>
      )}
      {state && state.next === null && <p role="status">You are set up.</p>}

      {bill && (
        <>
          <h2>Billing</h2>
          {bill.plan ? (
            <p>Plan: {bill.plan}</p>
          ) : (
            ["growth", "scale"].map((plan) => (
              <button
                key={plan}
                onClick={() => void run(() => call(`${base}/billing/subscribe`, "POST", { plan }))}
              >
                {plan}: {money(bill.plans[plan]!.setup, bill.currency)} to set up, then{" "}
                {money(bill.plans[plan]!.monthly, bill.currency)} a month
              </button>
            ))
          )}
          <ul>
            {bill.invoices.map((i) => (
              <li key={i.item}>
                {i.item}: {money(i.amount_minor, bill.currency)}, due {i.due}, {i.status}
              </li>
            ))}
          </ul>
        </>
      )}
    </main>
  );
}
