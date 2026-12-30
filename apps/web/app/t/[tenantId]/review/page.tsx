"use client";

import { SignInButton } from "@clerk/nextjs";
import Link from "next/link";
import { useParams } from "next/navigation";
import { useEffect, useState } from "react";
import { useApi } from "../../../useApi";
import { CAUSES } from "../causes";
import {
  Result,
  TestLine,
  day,
  type Effect,
  type Measured,
  type Test,
  type Verdict,
} from "../Result";

type Figures = {
  spend: number;
  leads: number;
  qualified: number;
  booked: number;
  messages?: number;
};
type Happened = {
  at: string;
  kind: "change" | "new_ads" | "by_hand" | "stopped";
  name: string | null;
  before: number | null;
  after: number | null;
  why: string | null;
};
type Week = {
  id: string;
  code_cause: string | null;
  cause: string | null;
  code_why: string;
  explanation: string | null;
  currency: string;
  figures: {
    first: string;
    last: string;
    now: Figures;
    before: Figures;
    happened: Happened[];
  };
};
type Review = {
  weeks: Week[];
  open: { id: string; summary: string; ads_ready: boolean }[];
  checks: { id: string; summary: string; on: string }[];
  tests: Test[];
  record: {
    id: string;
    summary: string;
    verdict: Verdict;
    result: Measured;
    judged_on: string;
    expected: Effect;
  }[];
};

function happened(h: Happened, money: (minor: number) => string) {
  const budget = h.before !== null && h.after !== null && h.before !== h.after;
  const from = budget ? `${money(h.before!)} to ${money(h.after!)} a day` : "";
  if (h.kind === "stopped")
    return "Your ads were stopped to protect your budget, or because you asked.";
  if (h.kind === "new_ads") return `New ads went live for "${h.name}".`;
  if (h.kind === "by_hand")
    return `${h.name} was changed in Ads Manager, not by us${from && `: ${from}`}.`;
  return `${h.name}: ${from || "paused"}. ${h.why ?? ""}`;
}

export default function ReviewPage() {
  const { tenantId } = useParams<{ tenantId: string }>();
  const { isLoaded, isSignedIn, call } = useApi();
  const [data, setData] = useState<Review | null>(null);
  const [shown, setShown] = useState(0);
  const [message, setMessage] = useState("");

  useEffect(() => {
    if (!isSignedIn) return;
    call<Review>(`tenants/${encodeURIComponent(tenantId)}/review`)
      .then(setData)
      .catch((e: Error) => setMessage(e.message));
  }, [call, isSignedIn, tenantId]);

  if (!isLoaded) return <p>Loading…</p>;
  if (!isSignedIn) return <SignInButton />;
  if (!data) return message ? <p role="alert">{message}</p> : <p>Loading…</p>;

  const recommendations = `/t/${tenantId}/recommendations`;
  const w = data.weeks[shown];
  const money = (minor: number) =>
    (minor / 100).toLocaleString(undefined, {
      style: "currency",
      currency: data.weeks[0]?.currency ?? "USD",
    });
  const each = (f: Figures, n: number) => (n ? money(f.spend / n) : "none yet");
  const rows: [string, (f: Figures) => string][] = [
    ["Spent", (f) => money(f.spend)],
    ["Leads", (f) => String(f.leads)],
    ["Message conversations from ads", (f) => String(f.messages ?? "–")],
    ["Cost per lead", (f) => each(f, f.leads)],
    ["Good leads so far", (f) => String(f.qualified)],
    ["Cost per good lead", (f) => each(f, f.qualified)],
    ["Booked so far", (f) => String(f.booked)],
  ];
  const running = data.tests.filter((t) => t.status !== "done");
  const finished = data.tests.filter((t) => t.status === "done");

  return (
    <main>
      <h1>Weekly review</h1>
      {!w ? (
        <p>
          Your first review comes with our first weekly look at your account.
        </p>
      ) : (
        <>
          {data.weeks.length > 1 && (
            <label>
              Week{" "}
              <select
                value={shown}
                onChange={(e) => setShown(Number(e.target.value))}
              >
                {data.weeks.map((x, i) => (
                  <option key={x.id} value={i}>
                    {day(x.figures.first)} to {day(x.figures.last)}
                  </option>
                ))}
              </select>
            </label>
          )}
          <h2>What happened</h2>
          <table>
            <caption>
              {day(w.figures.first)} to {day(w.figures.last)}, beside the seven
              days before
            </caption>
            <thead>
              <tr>
                <th></th>
                <th>This week</th>
                <th>Week before</th>
              </tr>
            </thead>
            <tbody>
              {rows.map(([name, of]) => (
                <tr key={name}>
                  <th scope="row">{name}</th>
                  <td>{of(w.figures.now)}</td>
                  <td>{of(w.figures.before)}</td>
                </tr>
              ))}
            </tbody>
          </table>
          <p>
            Both weeks count what was known on their last evening. Newer leads
            need time to turn out good.
          </p>
          {w.figures.happened.length > 0 ? (
            <ul>
              {w.figures.happened.map((h, i) => (
                <li key={i}>
                  {new Date(h.at).toLocaleDateString()}: {happened(h, money)}
                </li>
              ))}
            </ul>
          ) : (
            <p>Nothing was changed in your ads that week.</p>
          )}

          <h2>Why</h2>
          <p>
            <strong>{CAUSES[w.cause ?? w.code_cause ?? ""]}.</strong>{" "}
            {w.explanation ?? w.code_why}
          </p>
          {!w.explanation && (
            <p>
              This comes from our own check of the figures, without an AI
              explanation.
            </p>
          )}
        </>
      )}

      <h2>What happens next</h2>
      <ul>
        {data.open.map((r) => (
          <li key={r.id}>
            {r.ads_ready
              ? "New ads wait for your approval"
              : "Waiting for your answer"}
            : {r.summary} <Link href={recommendations}>See it</Link>
          </li>
        ))}
        {running.map((t) => (
          <li key={t.id}>
            <TestLine test={t} money={money} />
          </li>
        ))}
        {data.checks.map((c) => (
          <li key={c.id}>
            From {day(c.on)} we compare the result with what we expected:{" "}
            {c.summary}
          </li>
        ))}
        <li>We look at your account again next week.</li>
      </ul>

      <h2>What we have learned about your ads</h2>
      {data.record.length === 0 && finished.length === 0 && (
        <p>
          Nothing yet. A result needs a change that was carried out, and time to
          show.
        </p>
      )}
      <ul>
        {finished.map((t) => (
          <li key={t.id}>
            <TestLine test={t} money={money} />
          </li>
        ))}
        {data.record
          .filter((r) => !r.result.test)
          .map((r) => (
            <li key={r.id}>
              {day(r.judged_on)}: {r.summary}{" "}
              <Result
                verdict={r.verdict}
                result={r.result}
                expected={r.expected}
              />
            </li>
          ))}
      </ul>
      <p>
        Other things than our change can move these figures. That is why we only
        call a result better or worse when it is clear. What we learn here is
        used for your business only.
      </p>
    </main>
  );
}
