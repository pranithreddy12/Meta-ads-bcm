"use client";

import { SignInButton } from "@clerk/nextjs";
import { useParams } from "next/navigation";
import { useCallback, useEffect, useState } from "react";
import { useApi } from "../../../useApi";

const WAYS: Record<string, string> = { email: "Email", phone: "Calls", whatsapp: "WhatsApp" };

type Lead = {
  id: string;
  created_at: string;
  score: number | null;
  name: string | null;
  email: string | null;
  phone: string | null;
  agreed_to: string[];
};
const STAGES = ["contacted", "qualified", "booked", "won", "lost"];
const REASONS: [string, string][] = [
  ["price", "Price"],
  ["timing", "Not the right time"],
  ["no_reply", "Never replied"],
  ["not_a_fit", "Not a fit"],
  ["competitor", "Chose someone else"],
  ["other", "Other"],
];

export default function Leads() {
  const { tenantId } = useParams<{ tenantId: string }>();
  const { isLoaded, isSignedIn, call } = useApi();
  const base = `tenants/${encodeURIComponent(tenantId)}`;
  const [leads, setLeads] = useState<Lead[]>([]);
  const [message, setMessage] = useState("");
  // Lost and won each ask one more thing before they are saved.
  const [asking, setAsking] = useState<{ id: string; stage: string } | null>(null);

  const load = useCallback(async () => {
    try {
      setLeads(await call<Lead[]>(`${base}/leads`));
    } catch (e) {
      setMessage((e as Error).message);
    }
  }, [base, call]);

  useEffect(() => {
    if (isSignedIn) void load();
  }, [isSignedIn, load]);

  // The new-lead email links to one lead, whose row is not there until the list has loaded.
  useEffect(() => {
    if (leads.length) document.getElementById(window.location.hash.slice(1))?.scrollIntoView();
  }, [leads]);

  if (!isLoaded) return <p>Loading…</p>;
  if (!isSignedIn) return <SignInButton />;

  async function move(id: string, stage: string, more: object = {}) {
    try {
      await call(`${base}/leads/${id}/stage`, "POST", { stage, ...more });
      setAsking(null);
      setMessage("Saved. The stage is used to measure which ads bring good leads.");
    } catch (e) {
      setMessage((e as Error).message);
    }
  }

  return (
    <main>
      <h1>Leads</h1>
      {message && <p role="status">{message}</p>}
      <div className="scroll">
        <table>
          <thead>
            <tr><th>Received</th><th>Name</th><th>Email</th><th>Phone</th><th>Agreed to</th><th>Score</th><th>Stage</th></tr>
          </thead>
          <tbody>
            {leads.map((l) => (
              <tr key={l.id} id={l.id}>
                <td>{new Date(l.created_at).toLocaleString()}</td>
                <td>{l.name}</td>
                <td>{l.email}</td>
                <td>{l.phone}</td>
                <td>
                  {l.agreed_to.map((c) => WAYS[c] ?? c).join(", ") || "Nothing"}
                  {l.phone && !l.agreed_to.includes("phone") && (
                    <strong> Did not agree to calls</strong>
                  )}
                </td>
                <td>{l.score ?? "to review"}</td>
                <td>
                  <select
                    aria-label={`Stage for ${l.name ?? l.email ?? "this lead"}`}
                    defaultValue=""
                    onChange={(e) => {
                      const stage = e.target.value;
                      if (stage === "won" || stage === "lost") setAsking({ id: l.id, stage });
                      else void move(l.id, stage);
                    }}
                  >
                    <option value="" disabled>Set…</option>
                    {STAGES.map((s) => <option key={s}>{s}</option>)}
                  </select>
                  {asking?.id === l.id && (
                    <form
                      onSubmit={(e) => {
                        e.preventDefault();
                        const typed = String(new FormData(e.currentTarget).get("more") ?? "");
                        const more =
                          asking.stage === "lost"
                            ? { reason: typed }
                            : { value_minor: Math.round(Number(typed) * 100) };
                        void move(l.id, asking.stage, typed ? more : {});
                      }}
                    >
                      {asking.stage === "lost" ? (
                        <label>
                          Why?{" "}
                          <select name="more" defaultValue="">
                            <option value="">Not sure</option>
                            {REASONS.map(([k, label]) => <option key={k} value={k}>{label}</option>)}
                          </select>
                        </label>
                      ) : (
                        <label>
                          Sale value (optional){" "}
                          <input name="more" type="number" min="0.01" step="0.01" />
                        </label>
                      )}
                      <button>Save</button>
                    </form>
                  )}
                </td>
              </tr>
            ))}
          </tbody>
        </table>
      </div>
    </main>
  );
}
