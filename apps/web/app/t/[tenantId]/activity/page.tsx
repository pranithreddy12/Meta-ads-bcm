"use client";

import { SignInButton } from "@clerk/nextjs";
import { useParams } from "next/navigation";
import { useEffect, useState } from "react";
import { useApi } from "../../../useApi";

type Entry = { created_at: string; actor: string; action: string; target: string | null };

export default function Activity() {
  const { tenantId } = useParams<{ tenantId: string }>();
  const { isLoaded, isSignedIn, call } = useApi();
  const [entries, setEntries] = useState<Entry[]>([]);
  const [message, setMessage] = useState("");

  useEffect(() => {
    if (!isSignedIn) return;
    call<Entry[]>(`tenants/${encodeURIComponent(tenantId)}/audit`)
      .then(setEntries)
      .catch((e: Error) => setMessage(e.message));
  }, [isSignedIn, tenantId, call]);

  if (!isLoaded) return <p>Loading…</p>;
  if (!isSignedIn) return <SignInButton />;

  return (
    <main>
      <h1>Activity</h1>
      <p>The last 200 things that happened, newest first.</p>
      {message && <p role="alert">{message}</p>}
      <div className="scroll">
        <table>
          <thead><tr><th>When</th><th>Who</th><th>What</th><th>On</th></tr></thead>
          <tbody>
            {entries.map((e, i) => (
              <tr key={i}>
                <td>{new Date(e.created_at).toLocaleString()}</td>
                <td>{e.actor}</td>
                <td>{e.action}</td>
                <td>{e.target}</td>
              </tr>
            ))}
          </tbody>
        </table>
      </div>
    </main>
  );
}
