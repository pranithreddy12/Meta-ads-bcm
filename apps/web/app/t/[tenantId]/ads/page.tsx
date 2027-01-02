"use client";

import { SignInButton } from "@clerk/nextjs";
import { useParams } from "next/navigation";
import { useCallback, useEffect, useState, type FormEvent } from "react";
import { useApi } from "../../../useApi";
import { Owner } from "../role";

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
    has_image: boolean;
    has_video: boolean;
    content: { primary_text: string; headline: string; description: string };
  }[];
};
type Launch = {
  id: string;
  status: string;
  error: string | null;
  daily_budget: number;
  created_at: string;
  objects: { kind: string; meta_id: string | null; drift: string[] | null }[];
};

/** The picture that will run, so nobody launches what they have not seen. */
function AdImage({ path, alt }: { path: string; alt: string }) {
  const { blob } = useApi();
  const [url, setUrl] = useState("");
  const [failed, setFailed] = useState(false);
  useEffect(() => {
    let made = "";
    blob(path)
      .then((b) => setUrl((made = URL.createObjectURL(b))))
      .catch(() => setFailed(true));
    return () => URL.revokeObjectURL(made);
  }, [path, blob]);
  if (failed) return <p role="alert">The picture could not be loaded. Do not launch yet.</p>;
  return url ? <img src={url} alt={alt} width={270} /> : <p>Loading picture…</p>;
}

export default function Ads() {
  const { tenantId } = useParams<{ tenantId: string }>();
  const { isLoaded, isSignedIn, call } = useApi();
  const base = `tenants/${encodeURIComponent(tenantId)}`;
  const [claims, setClaims] = useState<Claim[]>([]);
  const [plans, setPlans] = useState<Plan[]>([]);
  const [launches, setLaunches] = useState<Launch[]>([]);
  const [message, setMessage] = useState("");
  const [currency, setCurrency] = useState("");

  const run = useCallback(
    async (work?: () => Promise<unknown>) => {
      setMessage("");
      try {
        await work?.();
        setCurrency((await call<{ currency: string }>(base)).currency);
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
    const form = new FormData(event.currentTarget);
    const budget = Math.round(Number(form.get("budget")) * 100);
    if (!window.confirm(`Start these ads at ${budget / 100} a day, paid by you to Meta?`)) return;
    void run(() =>
      call(`${base}/meta-ads/launches`, "POST", {
        plan_id: planId,
        daily_budget_minor: budget,
        special_ad_category: form.get("category") || null,
      }),
    );
  }

  return (
    <main>
      <h1>Ads</h1>
      {message && <p role="alert">{message}</p>}

      <h2>Claims</h2>
      <p>Ads may only state what you have approved here.</p>
      <ul>
        {claims.filter((c) => !c.revoked_at).map((c) => (
          <li key={c.id}>
            {c.text} (proof: {c.proof}){" "}
            {c.approved_at ? (
              <>
                approved{" "}
                <Owner>
                  <button onClick={() => void run(() => call(`${base}/claims/${c.id}/revoke`, "POST"))}>
                    Withdraw
                  </button>
                </Owner>
              </>
            ) : (
              <Owner>
                <button onClick={() => void run(() => call(`${base}/claims/${c.id}/approve`, "POST"))}>
                  Approve
                </button>
              </Owner>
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
      <Owner>
        <button onClick={() => void run(() => call(`${base}/meta-ads/plans`, "POST", { ads: 5 }))}>
          Make new ads
        </button>
      </Owner>{" "}
      <button onClick={() => void run()}>Refresh</button>
      {plans.map((p) => (
        <section key={p.id}>
          <h3>{p.status}{p.error ? `: ${p.error}` : ""}</h3>
          <ul>
            {p.creatives.map((ad) => (
              <li key={ad.id}>
                {ad.has_image && (
                  <AdImage
                    path={`${base}/meta-ads/creatives/${ad.id}/image`}
                    alt={ad.content.headline}
                  />
                )}
                {ad.has_video && <em>Video ad (your reel). </em>}
                <strong>{ad.content.headline}</strong> {ad.content.primary_text}{" "}
                <em>{ad.content.description}</em>{" "}
                {ad.verdict === "pass" ? "" : `Not used: ${ad.reasons.join(", ")}`}
              </li>
            ))}
          </ul>
          {p.status === "ready" && (
            <Owner>
              <form onSubmit={(e) => launch(p.id, e)}>
                <label>Daily budget <input name="budget" type="number" min="1" step="0.01" required /></label>
                <label>
                  Are these job ads?{" "}
                  <select name="category" defaultValue="">
                    <option value="">Let the checks decide</option>
                    <option value="NONE">No, not about jobs or hiring</option>
                    <option value="EMPLOYMENT">Yes, about jobs or hiring</option>
                  </select>
                </label>
                <button>Launch</button>
              </form>
            </Owner>
          )}
        </section>
      ))}

      <h2>Launches</h2>
      <p>For 3 days after connecting, nothing can be launched. Retry after that.</p>
      <ul>
        {launches.map((l) => (
          <li key={l.id}>
            {new Date(l.created_at).toLocaleDateString()}, {(l.daily_budget / 100).toFixed(2)}{" "}
            {currency} a day: {l.status}{l.error ? `: ${l.error}` : ""}{" "}
            {["blocked", "mismatch", "failed"].includes(l.status) && (
              <Owner>
                <button onClick={() => void run(() => call(`${base}/meta-ads/launches/${l.id}/retry`, "POST"))}>
                  Retry
                </button>
              </Owner>
            )}
            {l.objects
              .filter((o) => o.drift)
              .map((o, i) => (
                <p key={i} role="alert">
                  The {o.kind.replace("_", " ")} in Ads Manager no longer matches: {o.drift!.join("; ")}
                </p>
              ))}
          </li>
        ))}
      </ul>
    </main>
  );
}
