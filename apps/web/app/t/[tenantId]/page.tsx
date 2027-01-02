"use client";

import { SignInButton } from "@clerk/nextjs";
import { useParams } from "next/navigation";
import { useEffect, useState } from "react";
import { useApi } from "../../useApi";
import { Owner } from "./role";

type Ad = {
  id: string;
  name: string;
  status: string;
  spend: number;
  impressions: number;
  reach: number | null;
  clicks: number | null;
  leads: number;
  video_views: number | null;
  watch_seconds: number | null;
  messages: number;
};
type Activity = {
  at: string;
  what: string;
  target: string;
  reason: string;
  mode: string | null;
};
type Change = {
  id: string;
  name: string;
  summary: string;
  before: number | null;
  after: string | null;
  expires_at: string;
};
type Summary = {
  days: number;
  currency: string;
  synced_at: string | null;
  account_status: number | null;
  ads_paused: "paused" | "not_confirmed" | null;
  spend: number;
  leads: number;
  qualified: number;
  bookings: number;
  cost_per_lead: number | null;
  cost_per_qualified: number | null;
  ads: Ad[];
  activity: Activity[];
};

export default function Dashboard() {
  const { tenantId } = useParams<{ tenantId: string }>();
  const { isLoaded, isSignedIn, call } = useApi();
  const base = `tenants/${encodeURIComponent(tenantId)}`;
  const [data, setData] = useState<Summary | null>(null);
  const [message, setMessage] = useState("");
  const [waiting, setWaiting] = useState<Change[]>([]);

  useEffect(() => {
    if (!isSignedIn) return;
    call<Summary>(`${base}/dashboard?days=7`)
      .then(setData)
      .catch((e: Error) => setMessage(e.message));
    call<Change[]>(`${base}/meta-ads/changes`)
      .then(setWaiting)
      .catch((e: Error) => setMessage(e.message));
  }, [isSignedIn, base, call]);

  if (!isLoaded) return <p>Loading…</p>;
  if (!isSignedIn) return <SignInButton />;

  const money = (minor: number | null) =>
    minor === null || !data
      ? "–"
      : new Intl.NumberFormat(undefined, {
          style: "currency",
          currency: data.currency,
        }).format(minor / 100);

  async function answer(id: string, step: "approve" | "reject") {
    try {
      await call(`${base}/meta-ads/changes/${id}/${step}`, "POST");
      setWaiting((list) => list.filter((c) => c.id !== id));
    } catch (e) {
      setMessage(`Not saved: ${(e as Error).message}`);
    }
  }

  return (
    <main>
      <h1>Last 7 days</h1>
      {message && <p role="status">{message}</p>}
      {data && (
        <>
          {data.ads_paused === "not_confirmed" && (
            <p role="alert">
              Your ads may still be running. Pause them in Ads Manager.
            </p>
          )}
          {data.ads_paused === "paused" && <p role="status">Your ads are paused.</p>}
          {data.account_status !== null && data.account_status !== 1 && (
            <p role="alert">
              Your ad account is not active. Check Ads Manager.
            </p>
          )}
          {waiting.length > 0 && (
            <>
              <h2>Waiting for the owner&apos;s approval</h2>
              <ul>
                {waiting.map((c) => (
                  <li key={c.id}>
                    {c.name === "pause"
                      ? "Pause"
                      : `Daily budget ${money(c.before)} → ${money(Number(c.after))}`}
                    : {c.summary} (answer by {new Date(c.expires_at).toLocaleString()}){" "}
                    <Owner>
                      <button onClick={() => answer(c.id, "approve")}>
                        Approve
                      </button>
                    </Owner>{" "}
                    <Owner>
                      <button onClick={() => answer(c.id, "reject")}>
                        Reject
                      </button>
                    </Owner>
                  </li>
                ))}
              </ul>
            </>
          )}
          <ul className="stats">
            <li>
              Spend<strong>{money(data.spend)}</strong>
            </li>
            <li>
              Leads<strong>{data.leads}</strong>
            </li>
            <li>
              Qualified leads<strong>{data.qualified}</strong>
            </li>
            <li>
              Cost per lead<strong>{money(data.cost_per_lead)}</strong>
            </li>
            <li>
              Cost per qualified lead
              <strong>{money(data.cost_per_qualified)}</strong>
            </li>
            <li>
              Bookings<strong>{data.bookings}</strong>
            </li>
          </ul>
          <p>
            {data.synced_at
              ? `Updated ${new Date(data.synced_at).toLocaleString()}`
              : "No data from Meta yet."}
          </p>
          <h2>Ads</h2>
          <div className="scroll">
            <table>
              <thead>
                <tr>
                  <th>Ad</th>
                  <th>Status</th>
                  <th>Spend</th>
                  <th>Impressions</th>
                  <th>Reach</th>
                  <th>Clicks</th>
                  <th>Leads (conversions)</th>
                  <th>Video views</th>
                  <th>Seconds watched</th>
                  <th>Messages</th>
                </tr>
              </thead>
              <tbody>
                {data.ads.map((ad) => (
                  <tr key={ad.id}>
                    <td>{ad.name}</td>
                    <td>{ad.status.toLowerCase()}</td>
                    <td>{money(ad.spend)}</td>
                    <td>{ad.impressions}</td>
                    <td>{ad.reach ?? "–"}</td>
                    <td>{ad.clicks ?? "–"}</td>
                    <td>{ad.leads}</td>
                    <td>{ad.video_views ?? "–"}</td>
                    <td>{ad.watch_seconds ?? "–"}</td>
                    <td>{ad.messages}</td>
                  </tr>
                ))}
              </tbody>
            </table>
          </div>
          <h2>What Autopilot did this week</h2>
          {data.activity.length === 0 && <p>Nothing yet.</p>}
          <ul>
            {data.activity.map((item, index) => (
              <li key={index}>
                {new Date(item.at).toLocaleDateString()}: {item.reason}
                {item.mode === "shadow" &&
                  " (suggestion only, nothing was changed)"}
              </li>
            ))}
          </ul>
        </>
      )}
    </main>
  );
}
