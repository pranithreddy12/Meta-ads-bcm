"use client";

import { SignInButton } from "@clerk/nextjs";
import { useParams } from "next/navigation";
import { useEffect, useState, type FormEvent } from "react";
import { mapLink, type Area } from "../../../area";
import { useApi } from "../../../useApi";
import { OwnerForms, useOwner } from "../role";
import { removeBusiness } from "../../../operator/remove";

type Ask = { label: string; answers: string[]; good: string[]; at_least: number | null };
type Settings = {
  language: string;
  area: Area | null;
  questions: Ask[];
  banned_phrases: string[];
  qualified_means: string;
  first_email: string;
  also_by: ("phone" | "whatsapp")[];
  consent_wording: string | null;
  review_at_minor: number | null;
  review_min_qualified: number | null;
};
const EMAIL =
  "Hi {first_name},\n\nThanks for asking about {offer}. Pick a time that suits you: {booking_link}\n\nReply to this email if you have a question.";

/** "17.385, 78.486", as Google Maps copies it. */
function point(typed: string): [number, number] | null {
  const parts = typed.split(",").map((x) => x.trim());
  const [lat, lng] = parts.map(Number);
  const ok = parts.length === 2 && parts.every(Boolean) && Number.isFinite(lat) && Number.isFinite(lng);
  return ok ? [lat!, lng!] : null;
}

export default function BusinessSettings() {
  const { tenantId } = useParams<{ tenantId: string }>();
  const owner = useOwner();
  const { isLoaded, isSignedIn, call } = useApi();
  const base = `tenants/${encodeURIComponent(tenantId)}`;
  const [saved, setSaved] = useState<Settings | null>(null);
  const [currency, setCurrency] = useState("");
  const [name, setName] = useState("");
  const [ready, setReady] = useState(false);
  const [place, setPlace] = useState("");
  const [message, setMessage] = useState("");

  useEffect(() => {
    if (!isSignedIn) return;
    Promise.all([
      call<Settings | null>(`${base}/business-settings`),
      call<{ name: string; currency: string }>(base),
    ])
      .then(([settings, tenant]) => {
        setSaved(settings);
        setCurrency(tenant.currency);
        setName(tenant.name);
        setPlace(settings?.area ? `${settings.area.latitude}, ${settings.area.longitude}` : "");
        setReady(true);
      })
      .catch((e: Error) => setMessage(e.message));
  }, [isSignedIn, base, call]);

  if (!isLoaded) return <p>Loading…</p>;
  if (!isSignedIn) return <SignInButton />;

  async function save(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    const form = new FormData(event.currentTarget);
    const said = (name: string) => String(form.get(name) ?? "").trim();
    const lines = (name: string) => said(name).split("\n").map((x) => x.trim()).filter(Boolean);
    const number = (name: string) => (said(name) ? Number(said(name)) : null);
    const at = point(said("place"));
    if (said("place") && (!at || !said("radius"))) {
      setMessage("Not saved: the map point is two numbers with a comma, and it needs a distance.");
      return;
    }
    const questions = [0, 1, 2]
      .filter((i) => said(`label${i}`))
      .map((i) => ({
        label: said(`label${i}`),
        answers: [...lines(`good${i}`), ...lines(`other${i}`)],
        good: lines(`good${i}`),
        at_least: number(`least${i}`),
      }));
    const spend = number("review_at");
    try {
      await call(`${base}/business-settings`, "PUT", {
        language: said("language"),
        area: at && { latitude: at[0], longitude: at[1], radius_km: Number(said("radius")) },
        questions,
        banned_phrases: lines("banned"),
        qualified_means: said("qualified"),
        first_email: said("first_email"),
        also_by: form.getAll("also_by"),
        consent_wording: said("consent") || null,
        review_at_minor: spend === null ? null : Math.round(spend * 100),
        review_min_qualified: number("review_min"),
      });
      setMessage(
        "Saved. New ads and forms use this. If you changed where you sell, sign your limits again.",
      );
    } catch (e) {
      setMessage(`Not saved: ${(e as Error).message}`);
    }
  }

  async function remove() {
    try {
      await removeBusiness(name, window, async (body) => {
        await call(base, "DELETE", body);
        window.location.assign("/");
      });
    } catch (e) {
      setMessage(`Not deleted: ${(e as Error).message}`);
    }
  }

  const pin = point(place);
  return (
    <main>
      <h1>Business settings</h1>
      <p>
        What the ads, the lead form and the first email are made from. When you are new here, go back
        to <a href={`/t/${tenantId}/onboarding`}>Setup</a> after saving.
      </p>
      {ready && (
        <OwnerForms>
        <form onSubmit={save}>
          <h2>Where you sell</h2>
          <label>
            Map point: latitude, longitude. In Google Maps, right-click the place and click the two
            numbers to copy them. Leave empty to reach the whole country.{" "}
            <input name="place" value={place} onChange={(e) => setPlace(e.target.value)} placeholder="12.9716, 77.5946" />
          </label>
          {pin && (
            <p>
              <a href={mapLink(pin[0], pin[1])} target="_blank" rel="noreferrer">
                Check this point on a map
              </a>{" "}
              before you save. If it is in the wrong place, the two numbers may be swapped.
            </p>
          )}
          <label>
            Distance around it, in km (1 to 80){" "}
            <input name="radius" type="number" min="1" max="80" step="1" defaultValue={saved?.area?.radius_km ?? ""} />
          </label>
          <label>
            Language of your ads{" "}
            <input name="language" required maxLength={40} defaultValue={saved?.language ?? "English"} />
          </label>
          <p>
            Our word checks read English. In another language, a person has to read each ad before it
            goes out, and the email sign-off on the lead form stays in English.
          </p>

          <h2>What to ask a lead</h2>
          <p>
            One to three questions. Name, email and, if you ask for it below, phone are always on the
            form. Do not ask about health, religion, caste, money troubles or other private matters.
          </p>
          {[0, 1, 2].map((i) => {
            const q = saved?.questions[i];
            return (
              <fieldset key={i}>
                <legend>Question {i + 1}</legend>
                <label>Question <input name={`label${i}`} required={i === 0} maxLength={80} defaultValue={q?.label ?? ""} /></label>
                <label>
                  Answers that make a good lead, one a line{" "}
                  <textarea name={`good${i}`} rows={3} defaultValue={q?.good.join("\n") ?? ""} />
                </label>
                <label>
                  Other answers, one a line{" "}
                  <textarea name={`other${i}`} rows={3} defaultValue={q?.answers.filter((a) => !q.good.includes(a)).join("\n") ?? ""} />
                </label>
                <label>
                  No answers to choose from, and people type a number? It is a good lead from{" "}
                  <input name={`least${i}`} type="number" min="1" step="1" defaultValue={q?.at_least ?? ""} />
                </label>
              </fieldset>
            );
          })}
          <label>
            What makes a lead qualified? You mark leads by this, and results are measured by it{" "}
            <textarea name="qualified" required minLength={5} maxLength={500} rows={3} defaultValue={saved?.qualified_means ?? ""} />
          </label>

          <h2>How you follow up</h2>
          <p>Every lead is asked about email. What else do you use? Ticking one adds the phone number.</p>
          <label><input type="checkbox" name="also_by" value="phone" defaultChecked={saved?.also_by.includes("phone")} /> Phone calls</label>
          <label><input type="checkbox" name="also_by" value="whatsapp" defaultChecked={saved?.also_by.includes("whatsapp")} /> WhatsApp</label>
          <label>
            Wording of that box on the form. Name every way you ticked. Leave empty for ours{" "}
            <textarea name="consent" minLength={10} maxLength={300} rows={2} defaultValue={saved?.consent_wording ?? ""} />
          </label>
          <label>
            First email to a lead. {"{first_name}"}, {"{offer}"} and {"{booking_link}"} are filled in{" "}
            <textarea name="first_email" required minLength={20} maxLength={2000} rows={8} defaultValue={saved?.first_email ?? EMAIL} />
          </label>

          <h2>Limits on the words</h2>
          <label>
            Phrases your ads must never use, one a line{" "}
            <textarea name="banned" rows={4} defaultValue={saved?.banned_phrases.join("\n") ?? ""} />
          </label>

          <h2>When to stop and look</h2>
          <p>
            You and we get one email when this much is spent with too few qualified leads. The ads keep
            running until someone pauses them. Counting starts when you set or change these numbers.
          </p>
          <label>
            Spent, before tax ({currency}){" "}
            <input name="review_at" type="number" min="1" step="0.01" defaultValue={saved?.review_at_minor ? saved.review_at_minor / 100 : ""} />
          </label>
          <label>
            With fewer qualified leads than{" "}
            <input name="review_min" type="number" min="1" step="1" defaultValue={saved?.review_min_qualified ?? ""} />
          </label>
          <button>Save</button>
        </form>
        </OwnerForms>
      )}
      {message && <p role="status">{message}</p>}
      {owner && name && (
        <>
          <h2>Delete this business</h2>
          <p>Removes {name}, its leads, files and history. Only the owner can. It cannot be undone.</p>
          <button className="stop" onClick={() => void remove()}>Delete {name}</button>
        </>
      )}
    </main>
  );
}
