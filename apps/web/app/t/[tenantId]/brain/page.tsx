"use client";

import { SignInButton } from "@clerk/nextjs";
import { useParams } from "next/navigation";
import { useCallback, useEffect, useState, type FormEvent } from "react";
import { useApi } from "../../../useApi";
import { OwnerForms } from "../role";

type Fact = { key: string; value: unknown; confirmed_at: string | null };
type Questions = {
  available: { key: string; label: string; required: boolean }[];
  chosen: string[];
};
// Edited with their own controls below.
const HIDDEN = ["brand_kit", "lead_questions", "economics", "notes", "business_settings", "language", "niche_pack"];
type Economics = Record<string, number | string | null>;
// key, question, whether it is money
const NUMBERS: [string, string, boolean][] = [
  ["price_minor", "Your usual price", true],
  [
    "customer_revenue_minor",
    "What a typical customer pays in their first year",
    true,
  ],
  ["margin_pct", "Of that, the % left after the cost of delivering it", false],
  ["close_rate_pct", "Out of 100 good leads, how many buy", false],
  [
    "acquisition_share_pct",
    "Of the profit from a customer, the % you would spend to win one (25 if blank)",
    false,
  ],
  [
    "new_customers_per_month",
    "New customers you can take on each month",
    false,
  ],
];

export default function Brain() {
  const { tenantId } = useParams<{ tenantId: string }>();
  const { isLoaded, isSignedIn, call, upload } = useApi();
  const base = `tenants/${encodeURIComponent(tenantId)}`;
  const [facts, setFacts] = useState<Fact[]>([]);
  const [questions, setQuestions] = useState<Questions | null>(null);
  const [message, setMessage] = useState("");

  const run = useCallback(
    async (work?: () => Promise<unknown>, done = "") => {
      setMessage("");
      try {
        await work?.();
        setFacts(await call<Fact[]>(`${base}/brain/facts`));
        setQuestions(
          await call<Questions>(`${base}/meta-ads/lead-questions`).catch(
            () => null,
          ),
        );
        setMessage(done);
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

  const submit =
    (work: (form: FormData) => Promise<unknown>, done: string) =>
    (event: FormEvent<HTMLFormElement>) => {
      event.preventDefault();
      const form = new FormData(event.currentTarget);
      void run(() => work(form), done);
    };

  // A list stays a list: one item a line. Country codes may also be typed with commas.
  const saveFact = ({ key, value: before }: Fact) =>
    submit((form) => {
      const typed = String(form.get("value"));
      const split = key === "locations" ? /[\s,]+/ : /\n/;
      return call(`${base}/brain/facts/${key}`, "PUT", {
        value: Array.isArray(before)
          ? typed
              .split(split)
              .map((x) => x.trim())
              .filter(Boolean)
          : typed,
      });
    }, "Saved and confirmed.");

  const economics = (facts.find((f) => f.key === "economics")?.value ??
    {}) as Economics;
  const notes = String(facts.find((f) => f.key === "notes")?.value ?? "");
  const shown = (value: unknown) =>
    Array.isArray(value) ? value.join("\n") : String(value);

  return (
    <main>
      <h1>Business Brain</h1>
      <p>Ads and follow-up use only what you have confirmed.</p>
      {message && <p role="status">{message}</p>}

      <OwnerForms>
      <h2>Your notes</h2>
      <p>
        Anything Claude should know: what sells, what to avoid, what customers
        ask. It is read when ads, posts and plans are written, but an ad only
        states what you confirm below. Do not write customers&apos; names or
        contact details.
      </p>
      <form
        key={`notes:${notes}`}
        onSubmit={submit(
          (form) =>
            call(`${base}/brain/facts/notes`, "PUT", {
              value: String(form.get("notes")),
            }),
          "Notes saved.",
        )}
      >
        <label>
          Notes{" "}
          <textarea
            name="notes"
            maxLength={8000}
            cols={60}
            rows={8}
            defaultValue={notes}
          />
        </label>
        <button>Save notes</button>
      </form>

      <h2>Read my website</h2>
      <form
        onSubmit={submit(
          (form) =>
            call(`${base}/brain/read-website`, "POST", {
              url: form.get("url"),
            }),
          "Drafts added below and on the Ads page. Check and confirm each one.",
        )}
      >
        <label>
          Website{" "}
          <input name="url" type="url" required placeholder="https://" />
        </label>
        <button>Read</button>
      </form>

      <h2>Facts</h2>
      {facts
        .filter((f) => !HIDDEN.includes(f.key))
        .map((f) => (
          <form key={`${f.key}:${shown(f.value)}`} onSubmit={saveFact(f)}>
            <label>
              {f.key.replace(/_/g, " ")}{" "}
              {Array.isArray(f.value) ? (
                <textarea
                  name="value"
                  required
                  defaultValue={shown(f.value)}
                  cols={60}
                  rows={3}
                />
              ) : (
                <input
                  name="value"
                  required
                  defaultValue={shown(f.value)}
                  size={60}
                />
              )}
            </label>
            <button>{f.confirmed_at ? "Save" : "Confirm"}</button>
          </form>
        ))}

      <h2>Your numbers</h2>
      <p>
        Used to work out what a good lead is worth to you. They are never put in
        an ad. Leave blank anything you do not know.
      </p>
      <form
        key={`economics:${JSON.stringify(economics)}`}
        onSubmit={submit((form) => {
          const value: Economics = {
            sales_process: String(form.get("sales_process")).trim() || null,
          };
          for (const [key, , money] of NUMBERS) {
            const typed = String(form.get(key));
            value[key] = typed
              ? Math.round(Number(typed) * (money ? 100 : 1))
              : null;
          }
          return call(`${base}/brain/facts/economics`, "PUT", { value });
        }, "Numbers saved.")}
      >
        {NUMBERS.map(([key, label, money]) => (
          <label key={key}>
            {label}{" "}
            <input
              name={key}
              type="number"
              min={money ? "0.01" : "1"}
              max={key.endsWith("_pct") ? "100" : undefined}
              step={money ? "0.01" : "1"}
              defaultValue={
                economics[key] == null
                  ? ""
                  : Number(economics[key]) / (money ? 100 : 1)
              }
            />
          </label>
        ))}
        <label>
          Who contacts a new lead, how soon, and what happens next{" "}
          <textarea
            name="sales_process"
            maxLength={500}
            cols={60}
            rows={3}
            defaultValue={String(economics.sales_process ?? "")}
          />
        </label>
        <button>Save numbers</button>
      </form>

      <h2>Logo</h2>
      <p>PNG or JPEG, at most 1 MB. New ads use it.</p>
      <input
        type="file"
        aria-label="Logo file"
        accept="image/png,image/jpeg"
        onChange={(e) => {
          const file = e.target.files?.[0];
          if (file)
            void run(
              () => upload(`${base}/brand-assets/logo`, file),
              "Logo saved.",
            );
        }}
      />

      {questions && (
        <>
          <h2>Lead form questions</h2>
          <p>
            Up to three. New launches ask them. Lead scoring needs the required
            ones.
          </p>
          <form
            key={questions.chosen.join()}
            onSubmit={submit(
              (form) =>
                call(`${base}/meta-ads/lead-questions`, "PUT", {
                  // A disabled box is not sent with the form, so add the required ones.
                  keys: [
                    ...questions.available
                      .filter((q) => q.required)
                      .map((q) => q.key),
                    ...form.getAll("q"),
                  ],
                }),
              "Questions saved.",
            )}
          >
            {questions.available.map((q) => (
              <label key={q.key}>
                <input
                  type="checkbox"
                  name="q"
                  value={q.key}
                  defaultChecked={
                    q.required || questions.chosen.includes(q.key)
                  }
                  disabled={q.required}
                />{" "}
                {q.label}
                {q.required && " (required)"}
              </label>
            ))}
            <button>Save questions</button>
          </form>
        </>
      )}
      </OwnerForms>
    </main>
  );
}
