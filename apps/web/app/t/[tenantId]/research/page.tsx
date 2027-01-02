"use client";

import { SignInButton } from "@clerk/nextjs";
import { useParams } from "next/navigation";
import { useCallback, useEffect, useState, type FormEvent } from "react";
import { useApi } from "../../../useApi";
import { Owner } from "../role";

type Finding = {
  id: string;
  topic: string;
  competitor: string | null;
  statement: string;
  kind: "fact" | "inference";
  source: string;
  source_dated: string | null;
  quote: string | null;
  seen_on: string;
  expires_on: string;
  by_ai: boolean;
};
type Run = { status: string; kept: number; dropped: number; error: string | null };
type Research = { last_run: Run | null; findings: Finding[] };

const TOPICS: [string, string][] = [
  ["competitor", "Competitors, their offers and prices"],
  ["complaint", "What customers complain about"],
  ["demand", "Demand and busy months"],
];

const day = (iso: string) => new Date(`${iso}T00:00:00`).toLocaleDateString();

function progress(run: Run): string {
  if (run.status === "requested" || run.status === "working") {
    return "Looking now. This can take several minutes.";
  }
  if (run.status === "failed") return `The last search did not work: ${run.error}.`;
  const dropped = run.dropped
    ? ` Left out ${run.dropped} because the source could not be checked, or was too much to keep.`
    : "";
  return `The last search kept ${run.kept} findings.${dropped}${run.error ? ` Part of it did not work: ${run.error}.` : ""}`;
}

export default function ResearchPage() {
  const { tenantId } = useParams<{ tenantId: string }>();
  const { isLoaded, isSignedIn, call } = useApi();
  const base = `tenants/${encodeURIComponent(tenantId)}/research`;
  const [data, setData] = useState<Research | null>(null);
  const [message, setMessage] = useState("");

  const run = useCallback(
    async (work?: () => Promise<unknown>) => {
      setMessage("");
      try {
        await work?.();
        setData(await call<Research>(base));
      } catch (e) {
        setMessage((e as Error).message);
      }
    },
    [base, call],
  );

  useEffect(() => {
    if (isSignedIn) void run();
  }, [isSignedIn, run]);

  const busy = ["requested", "working"].includes(data?.last_run?.status ?? "");
  useEffect(() => {
    if (!busy) return;
    const timer = setInterval(() => void run(), 15_000);
    return () => clearInterval(timer);
  }, [busy, run]);

  if (!isLoaded) return <p>Loading…</p>;
  if (!isSignedIn) return <SignInButton />;

  function add(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    const form = event.currentTarget;
    const typed = Object.fromEntries(new FormData(form));
    void run(async () => {
      await call(`${base}/findings`, "POST", { ...typed, competitor: typed.competitor || null });
      form.reset();
    });
  }

  return (
    <main>
      <h1>Research</h1>
      <p>
        What is known about your market. A fact is something your team saw, or words we found on
        the page. An inference is worked out, or could not be checked. None of it goes into your
        ads.
      </p>
      {message && <p role="alert">{message}</p>}
      {data?.last_run && <p role="status">{progress(data.last_run)}</p>}
      <Owner>
        <button disabled={busy} onClick={() => void run(() => call(base, "POST"))}>
          Search the web
        </button>
      </Owner>

      {TOPICS.map(([topic, title]) => {
        const found = data?.findings.filter((f) => f.topic === topic) ?? [];
        return (
          <section key={topic}>
            <h2>{title}</h2>
            {data && !found.length && <p>Nothing yet.</p>}
            <ul>
              {found.map((f) => (
                <li key={f.id}>
                  {f.competitor && <strong>{f.competitor}: </strong>}
                  {f.statement} <em>({f.kind})</em>
                  {f.quote && <blockquote>“{f.quote}”</blockquote>}
                  <div>
                    Source:{" "}
                    {/^https?:\/\//i.test(f.source) ? (
                      <a href={f.source} target="_blank" rel="noopener noreferrer nofollow">
                        {f.source.split("/")[2]}
                      </a>
                    ) : (
                      f.source
                    )}
                    . {f.by_ai ? "Found" : "Added by your team, seen"} {day(f.seen_on)}
                    {f.source_dated && `; page dated ${f.source_dated}`}. Used until {day(f.expires_on)}.{" "}
                    <button
                      aria-label={`Remove: ${f.statement}`}
                      onClick={() => void run(() => call(`${base}/findings/${f.id}`, "DELETE"))}
                    >
                      Remove
                    </button>
                  </div>
                </li>
              ))}
            </ul>
          </section>
        );
      })}

      <h2>Add something you saw</h2>
      <p>
        For example an ad in{" "}
        <a href="https://www.facebook.com/ads/library/" target="_blank" rel="noopener noreferrer">
          Meta’s Ad Library
        </a>
        . We never read Meta’s pages ourselves. Competitors you name here are looked up in the next
        search.
      </p>
      <form onSubmit={add}>
        <label>
          About{" "}
          <select name="topic">
            {TOPICS.map(([topic, title]) => <option key={topic} value={topic}>{title}</option>)}
          </select>
        </label>
        <label>Competitor, if any <input name="competitor" maxLength={100} /></label>
        <label>
          What you saw <textarea name="statement" required maxLength={400} cols={60} rows={3} />
        </label>
        <label>
          This is{" "}
          <select name="kind">
            <option value="fact">a fact I saw</option>
            <option value="inference">my own conclusion</option>
          </select>
        </label>
        <label>
          Where: a link, or in words <input name="source" required maxLength={1000} size={60} />
        </label>
        <label>
          When you saw it, in the last three months{" "}
          <input name="seen_on" type="date" required max={new Date().toLocaleDateString("en-CA")} />
        </label>
        <button>Add</button>
      </form>
    </main>
  );
}
