"use client";

import { SignInButton } from "@clerk/nextjs";
import { useParams } from "next/navigation";
import { useCallback, useEffect, useState } from "react";
import { useApi } from "../../../useApi";

type Lead = {
  id: string;
  created_at: string;
  score: number | null;
  name: string | null;
  email: string | null;
  phone: string | null;
};
const STAGES = ["contacted", "qualified", "booked", "won", "lost"];

export default function Leads() {
  const { tenantId } = useParams<{ tenantId: string }>();
  const { isLoaded, isSignedIn, call } = useApi();
  const base = `tenants/${encodeURIComponent(tenantId)}`;
  const [leads, setLeads] = useState<Lead[]>([]);
  const [message, setMessage] = useState("");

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

  if (!isLoaded) return <p>Loading…</p>;
  if (!isSignedIn) return <SignInButton />;

  async function move(id: string, stage: string) {
    try {
      await call(`${base}/leads/${id}/stage`, "POST", { stage });
      setMessage("Saved. The stage is used to measure which ads bring good leads.");
    } catch (e) {
      setMessage((e as Error).message);
    }
  }

  return (
    <main>
      <h1>Leads</h1>
      <p><a href={`/t/${tenantId}`}>Dashboard</a></p>
      {message && <p role="status">{message}</p>}
      <div className="scroll">
        <table>
          <thead>
            <tr><th>Received</th><th>Name</th><th>Email</th><th>Phone</th><th>Score</th><th>Stage</th></tr>
          </thead>
          <tbody>
            {leads.map((l) => (
              <tr key={l.id}>
                <td>{new Date(l.created_at).toLocaleString()}</td>
                <td>{l.name}</td>
                <td>{l.email}</td>
                <td>{l.phone}</td>
                <td>{l.score ?? "to review"}</td>
                <td>
                  <select defaultValue="" onChange={(e) => void move(l.id, e.target.value)}>
                    <option value="" disabled>Set…</option>
                    {STAGES.map((s) => <option key={s}>{s}</option>)}
                  </select>
                </td>
              </tr>
            ))}
          </tbody>
        </table>
      </div>
    </main>
  );
}
