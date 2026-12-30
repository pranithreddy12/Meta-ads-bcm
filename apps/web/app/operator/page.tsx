"use client";

import { SignInButton } from "@clerk/nextjs";
import { useCallback, useEffect, useState, type FormEvent } from "react";
import { useApi } from "../useApi";
import { removeBusiness } from "./remove";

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
  ai_cap_micro_usd: number;
  searches: number;
  search_cap: number;
  search_micro_usd: number;
  plan: string | null;
  paid_minor: number;
  due_minor: number;
  margin_usd_minor: number;
  products: Record<string, string>;
  unpaid: { id: string; item: string; amount_minor: number; due: string }[];
};

type Decision = { created_at: string; rule: string; target: string; reason: string; mode: string };

function health(c: Client): string {
  if ((c.account_status !== null && c.account_status !== 1) || (c.errors ?? 0) >= 3) return "red";
  if (c.stuck_launches || c.dead_letters || c.stopped) return "amber";
  return "green";
}

export default function Operator() {
  const { isLoaded, isSignedIn, call } = useApi();
  const [clients, setClients] = useState<Client[]>([]);
  const [message, setMessage] = useState("");
  const [review, setReview] = useState<{ name: string; rows: Decision[] } | null>(null);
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

  const remove = (c: Client) =>
    void run(() =>
      removeBusiness(c.name, window, (body) => call(`operator/tenants/${c.id}`, "DELETE", body)),
    );

  function narrow(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    const form = new FormData(event.currentTarget);
    void run(() =>
      call("operator/kill-switch", "POST", {
        on: form.get("on") === "on",
        scope: form.get("scope"),
        target: form.get("target"),
        reason: form.get("reason"),
      }),
    );
  }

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
              <th>AI cost this month (US$)</th><th>Of that, web searches</th><th>Plan</th><th>Paid</th><th>Due</th>
              <th>Margin (US$)</th><th>Products</th><th></th>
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
                    onChange={(e) => {
                      const mode = e.target.value;
                      const reviewed =
                        mode === "autopilot" &&
                        window.confirm(
                          `Have you reviewed ${c.name}'s decision log? Once they have launched ` +
                            "ads themselves, autopilot also launches and publishes without their click.",
                        );
                      if (mode === "autopilot" && !reviewed) return;
                      void run(() =>
                        call(`operator/tenants/${c.id}/mode`, "POST", { mode, reviewed }),
                      );
                    }}
                  >
                    {!c.mode && <option value="">not installed</option>}
                    {["shadow", "supervised", "autopilot"].map((m) => <option key={m}>{m}</option>)}
                  </select>
                </td>
                <td>{c.stuck_launches + c.dead_letters}</td>
                <td>{c.waiting_changes}</td>
                <td>
                  {(c.ai_micro_usd / 1_000_000).toFixed(2)} of{" "}
                  {(c.ai_cap_micro_usd / 1_000_000).toFixed(2)}
                </td>
                <td>
                  {((c.searches * c.search_micro_usd) / 1_000_000).toFixed(2)} ({c.searches} of{" "}
                  {c.search_cap})
                </td>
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
                <td>{(c.margin_usd_minor / 100).toFixed(2)}</td>
                <td>
                  {Object.entries(c.products).map(([key, status]) => (
                    <label key={key}>
                      <input
                        type="checkbox"
                        checked={status === "installed"}
                        onChange={(e) => {
                          const on = e.target.checked;
                          if (on || window.confirm(`Switch ${key} off for ${c.name}? Ads already running keep running.`)) {
                            void run(() => call(`operator/tenants/${c.id}/products/${key}`, "PUT", { on }));
                          }
                        }}
                      />
                      {key}
                    </label>
                  ))}
                </td>
                <td>
                  <button
                    onClick={() =>
                      void run(async () => {
                        const rows = await call<Decision[]>(`operator/tenants/${c.id}/decisions`);
                        setReview({ name: c.name, rows });
                      })
                    }
                  >
                    Decisions
                  </button>
                  <button onClick={() => remove(c)}>Delete</button>
                </td>
              </tr>
            ))}
          </tbody>
        </table>
      </div>
      <p>Margin is money paid less AI cost. Message costs and your hours are not counted.</p>

      {review && (
        <>
          <h2>Decisions for {review.name}, last 14 days</h2>
          {review.rows.length === 0 && <p>None.</p>}
          <ul>
            {review.rows.map((d, i) => (
              <li key={i}>
                {new Date(d.created_at).toLocaleDateString()} [{d.mode}] {d.rule} on {d.target}: {d.reason}
              </li>
            ))}
          </ul>
        </>
      )}

      <h2>Stop one product or ad account</h2>
      <form onSubmit={narrow}>
        <label>
          Scope{" "}
          <select name="scope">
            <option value="product">product</option>
            <option value="account">ad account</option>
          </select>
        </label>
        <label>Product key or act_ id <input name="target" required /></label>
        <label>Reason <input name="reason" required /></label>
        <label><input type="checkbox" name="on" defaultChecked /> Stop (untick to release)</label>
        <button>Apply</button>
      </form>
    </main>
  );
}
