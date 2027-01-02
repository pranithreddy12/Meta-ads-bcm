"use client";

import { SignInButton } from "@clerk/nextjs";
import { useParams } from "next/navigation";
import { useCallback, useEffect, useState } from "react";
import { useApi } from "../../../useApi";
import { Owner } from "../role";
import { FindingLine, type Finding } from "../FindingLine";

type Target = {
  per_qualified: number | null;
  per_lead: number | null;
  profit: number | null;
  share_pct: number;
  close_pct: number | null;
  close_measured: boolean;
  qualified_pct: number;
  qualified_measured: boolean;
  missing: string[];
  doubts: string[];
};
type Option = {
  name: string;
  audience: string;
  offer: string;
  messages: { angle: string; idea: string }[];
  daily: number;
  month: number;
  split: { part: string; pct: number; month: number }[];
  good_leads: number | null;
  customers: number | null;
  why: string;
  risk: string;
  evidence: string[];
};
type Content = {
  currency: string;
  target: Target;
  options: Option[];
  recommended: number;
  reasons: string;
  main_risk: string;
  figures: Record<string, { is: string; shown: string; basis: string }>;
  findings: Record<string, Finding>;
};
type Plan = {
  id: string;
  month: string;
  status: string;
  error: string | null;
  content: Content;
  chosen: number | null;
  chosen_at: string | null;
};
type Strategy = {
  currency: string;
  month: string;
  target: Target;
  target_now: number | null;
  missing: string[];
  last: Plan | null;
  plan: Plan | null;
  chosen: Plan | null;
};

const PARTS: Record<string, string> = {
  running: "Ads already running",
  new: "New ads for these messages",
  test: "One small test",
};

const date = (iso: string) => new Date(`${iso}T00:00:00`);
const monthName = (iso: string) =>
  date(iso).toLocaleDateString(undefined, { month: "long", year: "numeric" });

function OptionDetails({
  option: o,
  content,
}: {
  option: Option;
  content: Content;
}) {
  const money = (minor: number) =>
    (minor / 100).toLocaleString(undefined, {
      style: "currency",
      currency: content.currency,
    });
  return (
    <>
      <p>{o.why}</p>
      <dl>
        <dt>Who it speaks to</dt>
        <dd>{o.audience}</dd>
        <dt>Offer</dt>
        <dd>{o.offer}</dd>
        <dt>Messages</dt>
        <dd>
          <ul>
            {o.messages.map((m, i) => (
              <li key={i}>
                <em>{m.angle}:</em> {m.idea}
              </li>
            ))}
          </ul>
        </dd>
        <dt>Budget</dt>
        <dd>
          {money(o.daily)} a day, about {money(o.month)} over 30 days
          <ul>
            {o.split.map((s) => (
              <li key={s.part}>
                {PARTS[s.part]}: {s.pct}%, {money(s.month)}
              </li>
            ))}
          </ul>
        </dd>
        <dt>If good leads cost the target</dt>
        <dd>
          {o.good_leads === null
            ? "Not known yet: the first weeks will show what a lead costs."
            : `Good leads: about ${o.good_leads}. Customers: about ${o.customers}. This is not a promise.`}
        </dd>
        <dt>Risk</dt>
        <dd>{o.risk}</dd>
        <dt>Based on</dt>
        <dd>
          <ul>
            {o.evidence.map((id) => {
              const figure = content.figures[id];
              const f = content.findings[id];
              if (figure) {
                return (
                  <li key={id}>
                    {figure.is}: {figure.shown} <em>({figure.basis})</em>
                  </li>
                );
              }
              return f ? (
                <li key={id}>
                  <FindingLine finding={f} />
                </li>
              ) : null;
            })}
          </ul>
        </dd>
      </dl>
    </>
  );
}

export default function StrategyPage() {
  const { tenantId } = useParams<{ tenantId: string }>();
  const { isLoaded, isSignedIn, call } = useApi();
  const base = `tenants/${encodeURIComponent(tenantId)}/strategy`;
  const [data, setData] = useState<Strategy | null>(null);
  const [message, setMessage] = useState("");

  const run = useCallback(
    async (work?: () => Promise<unknown>, done = "") => {
      if (work) setMessage("");
      try {
        await work?.();
        setData(await call<Strategy>(base));
        if (done) setMessage(done);
      } catch (e) {
        setMessage((e as Error).message);
      }
    },
    [base, call],
  );

  useEffect(() => {
    if (isSignedIn) void run();
  }, [isSignedIn, run]);

  const busy = ["requested", "working"].includes(data?.last?.status ?? "");
  useEffect(() => {
    if (!busy) return;
    const timer = setInterval(() => void run(), 15_000);
    return () => clearInterval(timer);
  }, [busy, run]);

  if (!isLoaded) return <p>Loading…</p>;
  if (!isSignedIn) return <SignInButton />;
  if (!data) return message ? <p role="alert">{message}</p> : <p>Loading…</p>;

  const money = (minor: number) =>
    (minor / 100).toLocaleString(undefined, {
      style: "currency",
      currency: data.currency,
    });
  const { target: t, plan, chosen } = data;
  const current =
    chosen && chosen.chosen !== null
      ? chosen.content.options[chosen.chosen]
      : null;
  const open = plan && plan.month === data.month ? plan : null;

  function choose(p: Plan, i: number, name: string) {
    const lead = p.content.target.per_lead;
    const from = data?.target_now ? `from ${money(data.target_now)} ` : "";
    const target =
      lead === null
        ? "Your target cost per lead does not change."
        : `Your target cost per lead goes ${from}to ${money(lead)}. Automatic rules judge your ads by it.`;
    const ask = `Use "${name}"? ${target} Budgets and ads do not change now.`;
    if (!window.confirm([...p.content.target.doubts, ask].join("\n\n"))) return;
    void run(
      () => call(`${base}/${p.id}/choose`, "POST", { option: i }),
      "Plan chosen.",
    );
  }

  return (
    <main>
      <h1>Strategy</h1>
      {message && <p role="status">{message}</p>}

      <h2>What a good lead is worth</h2>
      {t.per_qualified !== null && t.per_lead !== null ? (
        <>
          <p>
            Pay at most <strong>{money(t.per_qualified)}</strong> for a good
            lead, which is <strong>{money(t.per_lead)}</strong> for any lead.
            {!(t.close_measured && t.qualified_measured) &&
              " This is an estimate until you have more sales and leads on record."}
          </p>
          <ul>
            <li>
              Profit from a customer in their first year: {money(t.profit ?? 0)}
            </li>
            <li>Share of it to spend on winning them: {t.share_pct}%</li>
            <li>
              Good leads who buy: {t.close_pct}% (
              {t.close_measured ? "measured" : "your estimate"})
            </li>
            <li>
              Leads who are good: {t.qualified_pct}% (
              {t.qualified_measured ? "measured" : "our starting estimate"})
            </li>
          </ul>
          <p>
            {data.target_now
              ? `Your target cost per lead now is ${money(data.target_now)}.`
              : "You have no target cost per lead yet."}
          </p>
        </>
      ) : (
        <>
          <p>
            We cannot work this out yet. You can still make a plan: it is about
            finding out what a lead costs.
          </p>
          {t.missing.length > 0 && (
            <>
              <p>
                Not known yet (add them in the Business Brain when you can):
              </p>
              <ul>
                {t.missing.map((m) => (
                  <li key={m}>{m}</li>
                ))}
              </ul>
            </>
          )}
        </>
      )}
      {t.doubts.map((d) => (
        <p key={d} role="note">
          {d}
        </p>
      ))}
      {data.missing.length > 0 && (
        <>
          <p>To make a plan we need:</p>
          <ul>
            {data.missing.map((m) => (
              <li key={m}>{m}</li>
            ))}
          </ul>
        </>
      )}

      <h2>Your current plan</h2>
      {chosen && current ? (
        <>
          <h3>
            {current.name}, chosen for {monthName(chosen.month)}
            {chosen.chosen_at && ` on ${new Date(chosen.chosen_at).toLocaleDateString()}`}
          </h3>
          <OptionDetails option={current} content={chosen.content} />
        </>
      ) : (
        <p>You have not chosen a plan yet.</p>
      )}

      <h2>Options for {monthName(data.month)}</h2>
      {busy && (
        <p role="status">
          Working on your plan. This can take several minutes.
        </p>
      )}
      {data.last?.status === "failed" && (
        <p role="alert">The last try did not work: {data.last.error}.</p>
      )}
      {open ? (
        <>
          <p>
            <strong>
              We recommend{" "}
              {open.content.options[open.content.recommended]?.name}.
            </strong>{" "}
            {open.content.reasons}
          </p>
          <p>Main risk: {open.content.main_risk}</p>
          {open.content.options.map((o, i) => (
            <section key={o.name}>
              <h3>
                {o.name}
                {i === open.content.recommended && " (recommended)"}
              </h3>
              <OptionDetails option={o} content={open.content} />
              {open.chosen === i ? (
                <p>You chose this one.</p>
              ) : (
                <Owner>
                  <button
                    aria-label={`Choose ${o.name}`}
                    disabled={busy}
                    onClick={() => choose(open, i, o.name)}
                  >
                    Choose this plan
                  </button>
                </Owner>
              )}
            </section>
          ))}
        </>
      ) : (
        !busy && <p>No options yet.</p>
      )}

      <h2>{open ? "Make a new plan" : "Make a plan"}</h2>
      <p>
        It searches the web first if the last search is more than four weeks
        old. Choosing a plan sets your target cost per lead, if the plan has
        one. It does not change your ads or budgets.
      </p>
      <Owner>
        <button
          disabled={busy || data.missing.length > 0}
          onClick={() => void run(() => call(base, "POST"))}
        >
          {open ? "Make a new plan" : "Make a plan"}
        </button>
      </Owner>
    </main>
  );
}
