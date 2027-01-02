"use client";

import { SignInButton } from "@clerk/nextjs";
import Link from "next/link";
import { useParams } from "next/navigation";
import { useCallback, useEffect, useState } from "react";
import { useApi } from "../../../useApi";
import { Owner } from "../role";

type Turn = {
  id: string;
  at: string;
  woke: string;
  status: string;
  step: string | null;
  reason: string | null;
  ask: string;
  error: string | null;
  could: string[];
  did: "done" | "waiting" | "suggested" | "refused" | "nothing" | null;
  why_not: string;
  page: string;
  open: boolean;
};

const DID = {
  done: "Done",
  waiting: "Waiting for you",
  suggested: "Suggested only",
  refused: "Not done",
  nothing: "Nothing to do",
};
type Turns = { ai: boolean; real: boolean; turns: Turn[] };

export default function ClaudePage() {
  const { tenantId } = useParams<{ tenantId: string }>();
  const { isLoaded, isSignedIn, call } = useApi();
  const base = `tenants/${encodeURIComponent(tenantId)}/turns`;
  const [data, setData] = useState<Turns | null>(null);
  const [message, setMessage] = useState("");

  const run = useCallback(
    async (work?: () => Promise<unknown>) => {
      if (work) setMessage("");
      try {
        await work?.();
        setData(await call<Turns>(base));
      } catch (e) {
        setMessage((e as Error).message);
      }
    },
    [base, call],
  );

  useEffect(() => {
    if (isSignedIn) void run();
  }, [isSignedIn, run]);

  const busy = ["wanted", "working"].includes(data?.turns[0]?.status ?? "");
  useEffect(() => {
    if (!busy) return;
    const timer = setInterval(() => void run(), 5_000);
    return () => clearInterval(timer);
  }, [busy, run]);

  if (!isLoaded) return <p>Loading…</p>;
  if (!isSignedIn) return <SignInButton />;
  if (!data) return message ? <p role="alert">{message}</p> : <p>Loading…</p>;

  return (
    <main>
      <h1>Claude&apos;s choices</h1>
      <p>
        Claude looks at your business, picks the next step and carries out what
        your mode allows. On autopilot, once you have launched your first ads
        yourself, it also launches and publishes without your click. Starting a
        video is always yours. A real ad account only gets suggestions unless we
        have switched Claude on for it.
      </p>
      {data.real && (
        <p role="alert">
          This is a real ad account: what Claude carries out spends real money.
        </p>
      )}
      {message && <p role="alert">{message}</p>}
      {!data.ai && <p role="alert">AI is off, so Claude is not looking.</p>}
      <Owner>
        <button
          disabled={busy || !data.ai}
          onClick={() => void run(() => call(base, "POST"))}
        >
          Think now
        </button>
      </Owner>
      {busy && <p role="status">Thinking…</p>}
      {!data.turns.length && <p>Claude has not looked yet.</p>}
      {data.turns
        .filter((t) => t.status === "done" || t.status === "failed")
        .map((t) => (
          <section key={t.id}>
            <h2>{t.status === "failed" ? "It could not decide" : t.step}</h2>
            <p>
              <small>
                {new Date(t.at).toLocaleString()}, because {t.woke}
              </small>
            </p>
            <p>{t.status === "failed" ? t.error : t.reason}</p>
            {t.did && (
              <p>
                <strong>
                  {t.did === "waiting" && !t.open
                    ? "No longer waiting"
                    : DID[t.did]}
                </strong>
                {t.why_not && `: ${t.why_not}`}{" "}
                {t.page && t.open && t.did !== "done" && (
                  <Link href={`/t/${tenantId}/${t.page}`}>Go there</Link>
                )}
              </p>
            )}
            {t.ask && (
              <p role="note">
                <strong>It needs from you:</strong> {t.ask}
              </p>
            )}
            {t.could.length > 0 && (
              <details>
                <summary>What it could have picked</summary>
                <ul>
                  {t.could.map((c) => (
                    <li key={c}>{c}</li>
                  ))}
                </ul>
              </details>
            )}
          </section>
        ))}
    </main>
  );
}
