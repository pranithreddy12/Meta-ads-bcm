"use client";

import { useParams } from "next/navigation";
import { useCallback, useEffect, useState, type ReactNode } from "react";
import { useApi } from "../../useApi";
import { OwnerContext } from "./role";

type Switch = { id: string; reason: string; by_operator: boolean };
const PAGES = [
  ["", "Home"],
  ["review", "Weekly review"],
  ["leads", "Leads"],
  ["ads", "Ads"],
  ["settings", "Business settings"],
  ["brain", "Business Brain"],
  ["research", "Research"],
  ["strategy", "Strategy"],
  ["claude", "Claude's choices"],
  ["posts", "Posts"],
  ["files", "Photos and clips"],
  ["reels", "Reels"],
  ["recommendations", "Recommendations"],
  ["limits", "Limits"],
  ["activity", "Activity"],
  ["team", "Team"],
  ["onboarding", "Setup and billing"],
];
const OWNER_ONLY = ["team", "onboarding"];

/** Every client page: the menu, and Pause everything with its way back. */
export default function ClientLayout({ children }: { children: ReactNode }) {
  const { tenantId } = useParams<{ tenantId: string }>();
  const { isSignedIn, call } = useApi();
  const base = `tenants/${encodeURIComponent(tenantId)}`;
  const [stops, setStops] = useState<Switch[]>([]);
  const [message, setMessage] = useState("");
  const [owner, setOwner] = useState<boolean | null>(null);

  const load = useCallback(async () => {
    setStops(await call<Switch[]>(`${base}/kill-switches`));
  }, [base, call]);

  useEffect(() => {
    if (!isSignedIn) return;
    call<{ role: string }>(base)
      .then((t) => setOwner(t.role === "owner"))
      .catch((e: Error) => setMessage(e.message));
    load().catch((e: Error) => setMessage(e.message));
  }, [isSignedIn, base, call, load]);

  async function pause() {
    if (!window.confirm("Stop all automation and pause your ads?")) return;
    try {
      const { ads } = await call<{ ads: string }>(`${base}/kill-switches`, "POST", {});
      setMessage(
        ads === "paused"
          ? "Paused. Automation is stopped and Meta confirms your ads are paused."
          : "Automation is stopped, but we could NOT confirm your ads are paused. " +
              "Pause them in Ads Manager now. We have been alerted and keep trying.",
      );
      await load();
    } catch (e) {
      setMessage(`Not paused: ${(e as Error).message}. Pause in Ads Manager if it is urgent.`);
    }
  }

  async function resume(id: string) {
    if (!window.confirm("Let automation run again?")) return;
    try {
      await call(`${base}/kill-switches/${id}/release`, "POST");
      setMessage("Automation can run again. Paused ads stay paused until you turn them on in Ads Manager.");
      await load();
    } catch (e) {
      setMessage(`Still stopped: ${(e as Error).message}`);
    }
  }

  return (
    <>
      <header>
        <nav>
          <a href="/">Businesses</a>
          {PAGES.filter(([path]) => owner || !OWNER_ONLY.includes(path!)).map(([path, title]) => (
            <a key={title} href={`/t/${tenantId}${path ? `/${path}` : ""}`}>{title}</a>
          ))}
        </nav>
        {isSignedIn && <button className="stop" onClick={pause}>Pause everything</button>}
      </header>
      {stops.map((s) => (
        <p key={s.id} role="alert">
          Automation is stopped: {s.reason}{" "}
          {s.by_operator ? (
            "(set by us; contact us)"
          ) : owner ? (
            <button onClick={() => void resume(s.id)}>Resume</button>
          ) : (
            "(only the owner can resume)"
          )}
        </p>
      ))}
      {message && <p role="status">{message}</p>}
      <OwnerContext.Provider value={owner}>{children}</OwnerContext.Provider>
    </>
  );
}
