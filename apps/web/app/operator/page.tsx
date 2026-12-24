"use client";

import { SignInButton } from "@clerk/nextjs";
import { useCallback, useEffect, useState } from "react";
import { useApi } from "../useApi";

type Client = {
  id: string;
  name: string;
  mode: string | null;
  account_status: number | null;
  errors: number | null;
  stuck_launches: number;
  waiting_changes: number;
  dead_letters: number;
  stopped: number;
  ai_micro_usd: number;
  plan: string | null;
  paid_minor: number;
  due_minor: number;
  unpaid: { id: string; item: string; amount_minor: number; due: string }[];
};

function health(c: Client): string {
  if ((c.account_status !== null && c.account_status !== 1) || (c.errors ?? 0) >= 3) return "red";
  if (c.stuck_launches || c.dead_letters || c.stopped) return "amber";
  return "green";
}

export default function Operator() {
  const { isLoaded, isSignedIn, call } = useApi();
  const [clients, setClients] = useState<Client[]>([]);
  const [message, setMessage] = useState("");
  const [deletions, setDeletions] = useState<{ code: string; meta_user_id: string }[]>([]);

  const run = useCallback(
    async (work?: () => Promise<unknown>) => {
      setMessage("");
      try {
        await work?.();
        setClients(await call<Client[]>("operator/clients"));
        setDeletions(await call("operator/data-deletions"));
      } catch (e) {
        setMessage((e as Error).message);
      }
    },
    [call],
  );

  useEffect(() => {
    if (isSignedIn) void run();
  }, [isSignedIn, run]);

  if (!isLoaded) return <p>Loading…</p>;
  if (!isSignedIn) return <SignInButton />;

  const flip = (on: boolean) => {
    const reason = window.prompt(on ? "Why stop everything?" : "Why release the stop?");
    if (reason) void run(() => call("operator/kill-switch", "POST", { on, reason }));
  };

  return (
    <main>
      <header>
        <h1>Clients</h1>
        <button className="stop" onClick={() => flip(true)}>Stop everything</button>
        <button onClick={() => flip(false)}>Release</button>
      </header>
      {message && <p role="alert">{message}</p>}
      {deletions.map((d) => (
        <p key={d.code} role="alert">
          Meta data deletion requested by Facebook user {d.meta_user_id}.{" "}
          <button onClick={() => void run(() => call(`operator/data-deletions/${d.code}/done`, "POST"))}>
            Mark done
          </button>
        </p>
      ))}
      <div className="scroll">
        <table>
          <thead>
            <tr>
              <th>Client</th><th>Health</th><th>Mode</th><th>Stuck</th><th>Waiting</th>
              <th>AI cost (US$)</th><th>Plan</th><th>Paid</th><th>Due</th>
            </tr>
          </thead>
          <tbody>
            {clients.map((c) => (
              <tr key={c.id}>
                <td>{c.name}</td>
                <td>{health(c)}</td>
                <td>
                  <select
                    value={c.mode ?? ""}
                    onChange={(e) =>
                      void run(() =>
                        call(`operator/tenants/${c.id}/mode`, "POST", { mode: e.target.value }),
                      )
                    }
                  >
                    {!c.mode && <option value="">not installed</option>}
                    {["shadow", "supervised", "autopilot"].map((m) => <option key={m}>{m}</option>)}
                  </select>
                </td>
                <td>{c.stuck_launches + c.dead_letters}</td>
                <td>{c.waiting_changes}</td>
                <td>{(c.ai_micro_usd / 1_000_000).toFixed(2)}</td>
                <td>
                  <select
                    value={c.plan ?? ""}
                    onChange={(e) =>
                      void run(() =>
                        call(`operator/tenants/${c.id}/plan`, "PUT", { plan: e.target.value || null }),
                      )
                    }
                  >
                    <option value="">none</option>
                    {["pilot", "growth", "scale"].map((p) => <option key={p}>{p}</option>)}
                  </select>
                </td>
                <td>{(c.paid_minor / 100).toFixed(2)}</td>
                <td>
                  {(c.due_minor / 100).toFixed(2)}
                  {c.unpaid.map((i) => (
                    <button
                      key={i.id}
                      onClick={() => void run(() => call(`operator/invoices/${i.id}/paid`, "POST"))}
                    >
                      {i.item} paid
                    </button>
                  ))}
                </td>
              </tr>
            ))}
          </tbody>
        </table>
      </div>
    </main>
  );
}
