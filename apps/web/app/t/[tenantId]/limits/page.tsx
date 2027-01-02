"use client";

import { SignInButton } from "@clerk/nextjs";
import { useParams } from "next/navigation";
import { useCallback, useEffect, useState, type FormEvent } from "react";
import { mapLink, type Area } from "../../../area";
import { useApi } from "../../../useApi";
import { Owner } from "../role";

type Mandate = {
  version: number;
  daily_cap: number;
  weekly_cap: number;
  monthly_cap: number;
  max_step_pct: number;
  cooldown_hours: number;
  offers: string[];
  locations: string[];
  area: Area | null;
  mode: string;
  watchdog_may_pause: boolean;
  ends_at: string;
};

export default function Limits() {
  const { tenantId } = useParams<{ tenantId: string }>();
  const { isLoaded, isSignedIn, call } = useApi();
  const base = `tenants/${encodeURIComponent(tenantId)}`;
  const [mandate, setMandate] = useState<Mandate | null>(null);
  const [area, setArea] = useState<Area | null>(null); // where they say they sell now
  const [message, setMessage] = useState("");

  const load = useCallback(async () => {
    const settings = await call<{ area: Area | null } | null>(`${base}/business-settings`);
    setArea(settings?.area ?? null);
    setMandate(await call<Mandate>(`${base}/mandates/latest`));
  }, [base, call]);

  useEffect(() => {
    if (isSignedIn) load().catch(() => setMessage("No limits signed yet. Finish Setup first."));
  }, [isSignedIn, load]);

  if (!isLoaded) return <p>Loading…</p>;
  if (!isSignedIn) return <SignInButton />;

  async function sign(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    const form = new FormData(event.currentTarget);
    const minor = (name: string) => Math.round(Number(form.get(name)) * 100);
    const list = (name: string) =>
      String(form.get(name)).split(",").map((x) => x.trim()).filter(Boolean);
    const now = new Date();
    const end = new Date(now);
    end.setFullYear(end.getFullYear() + 1);
    try {
      await call(`${base}/mandates`, "POST", {
        accept: form.get("accept") === "on",
        signer_name: form.get("signer_name"),
        terms: {
          daily_cap: minor("daily"),
          weekly_cap: minor("weekly"),
          monthly_cap: minor("monthly"),
          max_step_pct: mandate!.max_step_pct,
          cooldown_hours: mandate!.cooldown_hours,
          offers: list("offers"),
          locations: list("locations").map((c) => c.toUpperCase()),
          area,
          mode: mandate!.mode,
          watchdog_may_pause: mandate!.watchdog_may_pause,
          starts_at: now.toISOString(),
          ends_at: end.toISOString(),
        },
      });
      await load();
      setMessage("Signed. The new limits apply from now.");
    } catch (e) {
      setMessage((e as Error).message);
    }
  }

  return (
    <main>
      <h1>Spending limits</h1>
      {message && <p role="status">{message}</p>}
      {mandate && (
        <>
          <p>
            Version {mandate.version}, ends {new Date(mandate.ends_at).toLocaleDateString()}.
            Signing again replaces it for one year.
          </p>
          <p>
            Signed now: ads show{" "}
            {mandate.area ? `within ${mandate.area.radius_km} km of a point` : "in the whole country"}.
            {JSON.stringify(mandate.area) !== JSON.stringify(area) && (
              <strong> This is not what your business settings say. Sign again before new ads.</strong>
            )}
          </p>
          <Owner>
            <form key={mandate.version} onSubmit={sign}>
              {(["daily", "weekly", "monthly"] as const).map((period) => (
                <label key={period}>
                  Most per {period.replace("ly", "").replace("dai", "day")}{" "}
                  <input
                    name={period}
                    type="number"
                    step="0.01"
                    min="1"
                    required
                    defaultValue={mandate[`${period}_cap`] / 100}
                  />
                </label>
              ))}
              <label>Offers (comma separated) <input name="offers" required defaultValue={mandate.offers.join(", ")} /></label>
              <label>Countries <input name="locations" required defaultValue={mandate.locations.join(", ")} /></label>
              {area && (
                <p>
                  Ads will show only within {area.radius_km} km of{" "}
                  <a href={mapLink(area.latitude, area.longitude)} target="_blank" rel="noreferrer">
                    this point
                  </a>
                  . Check it before you sign.
                </p>
              )}
              <label>Your full name <input name="signer_name" required /></label>
              <label><input type="checkbox" name="accept" required /> I accept these limits</label>
              <button>Sign new limits</button>
            </form>
          </Owner>
        </>
      )}
    </main>
  );
}
