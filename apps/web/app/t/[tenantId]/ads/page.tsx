"use client";

import { SignInButton } from "@clerk/nextjs";
import { useParams } from "next/navigation";
import { useCallback, useEffect, useState, type FormEvent } from "react";
import { useApi } from "../../../useApi";

type Claim = {
  id: string;
  text: string;
  proof: string;
  approved_at: string | null;
  revoked_at: string | null;
};
type Plan = {
  id: string;
  status: string;
  error: string | null;
  creatives: {
    id: string;
    verdict: string;
    reasons: string[];
    content: { primary_text: string; headline: string };
  }[];
};
type Launch = { id: string; status: string; error: string | null };

export default function Ads() {
  const { tenantId } = useParams<{ tenantId: string }>();
  const { isLoaded, isSignedIn, call } = useApi();
  const base = `tenants/${encodeURIComponent(tenantId)}`;
  const [claims, setClaims] = useState<Claim[]>([]);
  const [plans, setPlans] = useState<Plan[]>([]);
  const [launches, setLaunches] = useState<Launch[]>([]);
  const [message, setMessage] = useState("");

  const run = useCallback(
    async (work?: () => Promise<unknown>) => {
      setMessage("");
      try {
        await work?.();
        setClaims(await call<Claim[]>(`${base}/claims`));
        setPlans(await call<Plan[]>(`${base}/meta-ads/plans`));
        setLaunches(await call<Launch[]>(`${base}/meta-ads/launches`));
      } catch (e) {
        setMessage((e as Error).message);
      }
    },
    [base, call],
  );

  useEffect(() => {
    if (isSignedIn) void run();
  }, [isSignedIn, run]);

  if (!isLoaded) return <p>Loading…</p>;
  if (!isSignedIn) return <SignInButton />;

  function addClaim(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    const form = event.currentTarget;
    const data = new FormData(form);
    void run(async () => {
      await call(`${base}/claims`, "POST", { text: data.get("text"), proof: data.get("proof") });
      form.reset();
    });
  }

  function launch(planId: string, event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    const budget = Math.round(Number(new FormData(event.currentTarget).get("budget")) * 100);
    if (!window.confirm(`Start these ads at ${budget / 100} a day, paid by you to Meta?`)) return;
    void run(() =>
      call(`${base}/meta-ads/launches`, "POST", { plan_id: planId, daily_budget_minor: budget }),
    );
  }

  return (
    <main>
      <h1>Ads</h1>
      <p><a href={`/t/${tenantId}`}>Dashboard</a></p>
      {message && <p role="alert">{message}</p>}

      <h2>Claims</h2>
      <p>Ads may only state what you have approved here.</p>
      <ul>
        {claims.filter((c) => !c.revoked_at).map((c) => (
          <li key={c.id}>
            {c.text} (proof: {c.proof}){" "}
            {c.approved_at ? (
              "approved"
            ) : (
              <button onClick={() => void run(() => call(`${base}/claims/${c.id}/approve`, "POST"))}>
                Approve
              </button>
            )}
          </li>
        ))}
      </ul>
      <form onSubmit={addClaim}>
        <label>Claim <input name="text" required /></label>
        <label>Proof <input name="proof" required /></label>
        <button>Add</button>
      </form>

      <h2>Ads to launch</h2>
      <button onClick={() => void run(() => call(`${base}/meta-ads/plans`, "POST", { ads: 5 }))}>
        Make new ads
      </button>{" "}
      <button onClick={() => void run()}>Refresh</button>
      {plans.map((p) => (
        <section key={p.id}>
          <h3>{p.status}{p.error ? `: ${p.error}` : ""}</h3>
          <ul>
            {p.creatives.map((ad) => (
              <li key={ad.id}>
                <strong>{ad.content.headline}</strong> {ad.content.primary_text}{" "}
                {ad.verdict === "pass" ? "" : `Not used: ${ad.reasons.join(", ")}`}
              </li>
            ))}
          </ul>
          {p.status === "ready" && (
            <form onSubmit={(e) => launch(p.id, e)}>
              <label>Daily budget <input name="budget" type="number" min="1" step="0.01" required /></label>
              <button>Launch</button>
            </form>
          )}
        </section>
      ))}

      <h2>Launches</h2>
      <p>For 3 days after connecting, nothing can be launched. Retry after that.</p>
      <ul>
        {launches.map((l) => (
          <li key={l.id}>
            {l.status}{l.error ? `: ${l.error}` : ""}{" "}
            {["blocked", "mismatch", "failed"].includes(l.status) && (
              <button onClick={() => void run(() => call(`${base}/meta-ads/launches/${l.id}/retry`, "POST"))}>
                Retry
              </button>
            )}
          </li>
        ))}
      </ul>
    </main>
  );
}
