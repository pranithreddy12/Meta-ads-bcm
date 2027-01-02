"use client";

import { SignInButton } from "@clerk/nextjs";
import { useParams } from "next/navigation";
import { useCallback, useEffect, useState, type FormEvent } from "react";
import { useApi } from "../../../useApi";

type Team = {
  members: { id: string; name: string | null; role: "owner" | "member" }[];
  invites: { id: string; name: string; expires_at: string }[];
};

export default function TeamPage() {
  const { tenantId } = useParams<{ tenantId: string }>();
  const { isLoaded, isSignedIn, call } = useApi();
  const base = `tenants/${encodeURIComponent(tenantId)}/team`;
  const [team, setTeam] = useState<Team | null>(null);
  const [link, setLink] = useState("");
  const [message, setMessage] = useState("");

  const run = useCallback(
    async (work?: () => Promise<unknown>) => {
      setMessage("");
      try {
        await work?.();
        setTeam(await call<Team>(base));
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

  function invite(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    const form = event.currentTarget;
    const name = new FormData(form).get("name");
    void run(async () => {
      const { token } = await call<{ token: string }>(`${base}/invites`, "POST", { name });
      // After the #, so the secret is never sent to a server or kept in its logs.
      setLink(`${window.location.origin}/join#${token}`);
      form.reset();
    });
  }

  const remove = (key: string, ask: string) => {
    if (window.confirm(ask)) void run(() => call(`${base}/${encodeURIComponent(key)}`, "DELETE"));
  };

  return (
    <main>
      <h1>Team</h1>
      <p>
        Staff can see this business, work its leads and pause everything. Only you can spend,
        publish, sign limits or change settings.
      </p>
      {message && <p role="alert">{message}</p>}
      {team && (
        <>
          <ul>
            {team.members.map((p) => (
              <li key={p.id}>
                {p.role === "owner" ? "Owner" : `${p.name} (staff)`}{" "}
                {p.role === "member" && (
                  <button onClick={() => remove(p.id, `Remove ${p.name}? They lose access at once.`)}>
                    Remove
                  </button>
                )}
              </li>
            ))}
            {team.invites.map((i) => (
              <li key={i.id}>
                {i.name}: link not used yet, works until {new Date(i.expires_at).toLocaleDateString()}{" "}
                <button onClick={() => remove(i.id, `Withdraw the link for ${i.name}?`)}>Withdraw</button>
              </li>
            ))}
          </ul>
          <h2>Add someone</h2>
          <form onSubmit={invite}>
            <label>Their name <input name="name" required maxLength={80} /></label>
            <button>Make a link</button>
          </form>
          {link && (
            <label>
              Send this link to them, and only to them. It is shown once and works for one person.
              <input readOnly value={link} size={60} onFocus={(e) => e.target.select()} />
            </label>
          )}
        </>
      )}
    </main>
  );
}
