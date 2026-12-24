"use client";

import { SignInButton, useAuth } from "@clerk/nextjs";
import { useParams } from "next/navigation";
import { useCallback, useEffect, useState } from "react";

type Ad = {
  id: string;
  name: string;
  status: string;
  spend: number;
  impressions: number;
  reach: number | null;
  clicks: number | null;
  leads: number;
};
type Activity = { at: string; what: string; target: string; reason: string; mode: string | null };
type Change = {
  id: string;
  name: string;
  summary: string;
  before: number | null;
  after: string | null;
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
  const { isLoaded, isSignedIn, getToken } = useAuth();
  const [data, setData] = useState<Summary | null>(null);
  const [message, setMessage] = useState("");
  const [waiting, setWaiting] = useState<Change[]>([]);

  const call = useCallback(
    async (path: string, init: RequestInit = {}) => {
      const response = await fetch(`/api/tenants/${encodeURIComponent(tenantId)}/${path}`, {
        ...init,
        headers: {
          "Content-Type": "application/json",
          Authorization: `Bearer ${await getToken()}`,
        },
      });
      if (!response.ok) throw new Error(`Request failed (${response.status})`);
      return response;
    },
    [tenantId, getToken],
  );

  useEffect(() => {
    if (!isSignedIn) return;
    call("dashboard?days=7")
      .then((r) => r.json() as Promise<Summary>)
      .then(setData)
      .catch((e: Error) => setMessage(e.message));
    call("meta-ads/changes")
      .then((r) => r.json() as Promise<Change[]>)
      .then(setWaiting)
      .catch((e: Error) => setMessage(e.message));
  }, [isSignedIn, call]);

  if (!isLoaded) return <p>Loading…</p>;
  if (!isSignedIn) return <SignInButton />;

  const money = (minor: number | null) =>
    minor === null || !data
      ? "–"
      : new Intl.NumberFormat(undefined, { style: "currency", currency: data.currency }).format(
          minor / 100,
        );

  async function pause() {
    if (!window.confirm("Stop all automation and pause your ads?")) return;
    try {
      const reply = await call("kill-switches", { method: "POST", body: JSON.stringify({}) });
      const { ads } = (await reply.json()) as { ads: "paused" | "not_confirmed" };
      setMessage(
        ads === "paused"
          ? "Paused. Automation is stopped and Meta confirms your ads are paused."
          : "Automation is stopped, but we could NOT confirm your ads are paused. " +
              "Pause them in Ads Manager now. We have been alerted and keep trying.",
      );
    } catch (e) {
      setMessage(`Not paused: ${(e as Error).message}. Pause in Ads Manager if it is urgent.`);
    }
  }

  async function answer(id: string, step: "approve" | "reject") {
    try {
      await call(`meta-ads/changes/${id}/${step}`, { method: "POST" });
      setWaiting((list) => list.filter((c) => c.id !== id));
    } catch (e) {
      setMessage(`Not saved: ${(e as Error).message}`);
    }
  }

  return (
    <main>
      <header>
        <h1>Last 7 days</h1>
        <button className="stop" onClick={pause}>
          Pause everything
        </button>
      </header>
      <p>
        <a href={`/t/${tenantId}/leads`}>Leads</a> · <a href={`/t/${tenantId}/ads`}>Ads</a> ·{" "}
        <a href={`/t/${tenantId}/onboarding`}>Setup and billing</a>
      </p>
      {message && <p role="status">{message}</p>}
      {data && (
        <>
          {data.ads_paused === "not_confirmed" && (
            <p role="alert">Your ads may still be running. Pause them in Ads Manager.</p>
          )}
          {data.account_status !== null && data.account_status !== 1 && (
            <p role="alert">Your ad account is not active. Check Ads Manager.</p>
          )}
          {waiting.length > 0 && (
            <>
              <h2>Waiting for your approval</h2>
              <ul>
                {waiting.map((c) => (
                  <li key={c.id}>
                    {c.name === "pause"
                      ? "Pause"
                      : `Daily budget ${money(c.before)} → ${money(Number(c.after))}`}
                    : {c.summary}{" "}
                    <button onClick={() => answer(c.id, "approve")}>Approve</button>{" "}
                    <button onClick={() => answer(c.id, "reject")}>Reject</button>
                  </li>
                ))}
              </ul>
            </>
          )}
          <ul className="stats">
            <li>Spend<strong>{money(data.spend)}</strong></li>
            <li>Leads<strong>{data.leads}</strong></li>
            <li>Qualified leads<strong>{data.qualified}</strong></li>
            <li>Cost per qualified lead<strong>{money(data.cost_per_qualified)}</strong></li>
            <li>Bookings<strong>{data.bookings}</strong></li>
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
                  <th>Ad</th><th>Status</th><th>Spend</th><th>Impressions</th><th>Reach</th>
                  <th>Clicks</th><th>Leads (conversions)</th>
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
                {item.mode === "shadow" && " (suggestion only, nothing was changed)"}
              </li>
            ))}
          </ul>
        </>
      )}
    </main>
  );
}
