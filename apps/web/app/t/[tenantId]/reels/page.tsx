"use client";

import { SignInButton } from "@clerk/nextjs";
import { useParams } from "next/navigation";
import { useCallback, useEffect, useState, type FormEvent } from "react";
import { useApi } from "../../../useApi";
import { Owner, useOwner } from "../role";

type Plan = {
  id: string;
  status: string;
  content: { offer?: string } | null;
  created_at: string;
};
type Media = { id: string; kind: "photo" | "clip"; name: string };
type Reel = {
  id: string;
  status: "wanted" | "rendering" | "ready" | "approved" | "blocked" | "failed";
  created_at: string;
  title: string;
  reasons: string[];
  words: string[] | null;
};

const STATUS: Record<Reel["status"], string> = {
  wanted: "Waiting to be sent",
  rendering: "Being edited",
  ready: "Ready for you to check",
  approved: "Approved",
  blocked: "Not allowed to be used",
  failed: "Could not be made",
};

const FACTS = [
  ["offering", "Product or service", 60, true],
  ["price", "Price, with currency (optional)", 40, false],
  ["location", "Location (optional)", 60, false],
  ["offer", "Current offer (optional)", 80, false],
  ["timing", "Dates or opening hours (optional)", 60, false],
] as const;

export default function ReelsPage() {
  const { tenantId } = useParams<{ tenantId: string }>();
  const owner = useOwner();
  const { isLoaded, isSignedIn, call, blob } = useApi();
  const tenant = `tenants/${encodeURIComponent(tenantId)}`;
  const base = `${tenant}/reels`;
  const [data, setData] = useState<{
    available: boolean;
    reels: Reel[];
  } | null>(null);
  const [files, setFiles] = useState<Media[]>([]);
  const [plans, setPlans] = useState<Plan[]>([]);
  const [picked, setPicked] = useState<string[]>([]);
  const [message, setMessage] = useState("");
  const [shown, setShown] = useState<{ id: string; url: string } | null>(null);

  const run = useCallback(
    async (work?: () => Promise<unknown>) => {
      try {
        await work?.();
        setData(await call<{ available: boolean; reels: Reel[] }>(base));
      } catch (e) {
        setMessage((e as Error).message);
      }
    },
    [base, call],
  );

  useEffect(() => {
    if (!isSignedIn) return;
    void run(async () => {
      setFiles(await call<Media[]>(`${tenant}/media`));
      setPlans(await call<Plan[]>(`${tenant}/meta-ads/plans`));
    });
  }, [isSignedIn, run, call, tenant]);

  const waiting = data?.reels.some(
    (r) => r.status === "wanted" || r.status === "rendering",
  );
  useEffect(() => {
    if (!waiting) return;
    const timer = setInterval(() => void run(), 10_000);
    return () => clearInterval(timer);
  }, [waiting, run]);

  useEffect(
    () => () => void (shown && URL.revokeObjectURL(shown.url)),
    [shown],
  );

  if (!isLoaded) return <p>Loading…</p>;
  if (!isSignedIn) return <SignInButton />;
  if (!data) return message ? <p role="alert">{message}</p> : <p>Loading…</p>;

  const clips = files.filter((f) => f.kind === "clip");
  const photos = files.filter((f) => f.kind === "photo");

  function make(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    const form = new FormData(event.currentTarget);
    const text = (name: string) => String(form.get(name) ?? "").trim();
    setMessage("");
    void run(async () => {
      await call(base, "POST", {
        clip_id: text("clip"),
        ...Object.fromEntries(FACTS.map(([name]) => [name, text(name)])),
        cta_word: text("cta_word"),
        style: text("style"),
        photos: picked.map((id) => ({ id, label: text(`label-${id}`) })),
        facts_are_correct: true,
      });
      setMessage("Sent. Editing takes a few minutes.");
    });
  }

  const ready = plans.filter((p) => p.status === "ready");

  /** A form under one reel: its fields go to `path`, and the screen says what happened. */
  function send(
    path: string,
    said: string,
    extra: Record<string, unknown> = {},
  ) {
    return (event: FormEvent<HTMLFormElement>) => {
      event.preventDefault();
      const form = event.currentTarget;
      const fields = Object.fromEntries(new FormData(form));
      setMessage("");
      void run(async () => {
        await call(path, "POST", { ...fields, ...extra });
        form.reset();
        setMessage(said);
      });
    };
  }

  return (
    <main>
      <h1>Reels</h1>
      <p>
        Upload a clip of you talking under Photos and clips, and we edit it into
        a reel. Nothing goes out until you approve it and then post it or add it
        to an ad plan.
      </p>
      {message && <p role="status">{message}</p>}
      {!data.available && <p>Clip editing is not set up yet.</p>}

      {data.available && clips.length === 0 && <p>Upload a clip first.</p>}
      {data.available && clips.length > 0 && (
        <Owner>
          <form onSubmit={make}>
            <label>
              Clip (6 to 90 seconds, with sound)
              <select name="clip" required>
                {clips.map((c) => (
                  <option key={c.id} value={c.id}>
                    {c.name}
                  </option>
                ))}
              </select>
            </label>
            {FACTS.map(([name, label, max, required]) => (
              <label key={name}>
                {label}
                <input name={name} maxLength={max} required={required} />
              </label>
            ))}
            <label>
              Word people should message you (optional)
              <input name="cta_word" maxLength={12} />
            </label>
            <label>
              Look
              <select name="style">
                <option value="chat">Phone chat</option>
                <option value="kinetic">Moving type</option>
              </select>
            </label>
            {photos.map((p) => (
              <div key={p.id}>
                <label>
                  <input
                    type="checkbox"
                    checked={picked.includes(p.id)}
                    disabled={!picked.includes(p.id) && picked.length >= 10}
                    onChange={(e) =>
                      setPicked((now) =>
                        e.target.checked
                          ? [...now, p.id]
                          : now.filter((id) => id !== p.id),
                      )
                    }
                  />{" "}
                  Use photo {p.name}
                </label>
                {picked.includes(p.id) && (
                  <label>
                    What {p.name} shows
                    <input name={`label-${p.id}`} maxLength={30} required />
                  </label>
                )}
              </div>
            ))}
            <label>
              <input type="checkbox" required /> These facts are correct.
            </label>
            <button>Make a reel</button>
          </form>
        </Owner>
      )}

      {data.reels.map((reel) => (
        <section key={reel.id}>
          <h3>{reel.title}</h3>
          <p>
            {STATUS[reel.status]} ·{" "}
            {new Date(reel.created_at).toLocaleDateString()}
          </p>
          {reel.reasons.map((reason) => (
            <p key={reason}>{reason}</p>
          ))}
          {reel.words && (
            <details>
              <summary>What is said and shown</summary>
              {reel.words.map((line, index) => (
                <p key={index}>{line}</p>
              ))}
            </details>
          )}
          {shown?.id === reel.id && (
            <video src={shown.url} controls style={{ maxWidth: "20rem" }} />
          )}
          {["ready", "approved", "blocked"].includes(reel.status) && (
            <button
              onClick={() =>
                void run(async () =>
                  setShown({
                    id: reel.id,
                    url: URL.createObjectURL(
                      await blob(`${base}/${reel.id}/video`),
                    ),
                  }),
                )
              }
            >
              Watch
            </button>
          )}
          {reel.status === "ready" && (
            <Owner>
              <button
                onClick={() =>
                  void run(() => call(`${base}/${reel.id}/approve`, "POST"))
                }
              >
                Approve
              </button>
            </Owner>
          )}
          {owner && reel.status === "approved" && (
            <>
              <details>
                <summary>Post it on your Page</summary>
                <form
                  onSubmit={(e) =>
                    send(`${tenant}/posts`, "Scheduled. See it under Posts.", {
                      reel_id: reel.id,
                      publish_at: new Date().toISOString(),
                    })(e)
                  }
                >
                  <label>
                    Text of the post
                    <textarea name="body" required maxLength={1500} rows={3} />
                  </label>
                  <button>Post now</button>
                </form>
              </details>
              <details>
                <summary>Use it as a video ad</summary>
                {ready.length === 0 ? (
                  <p>Make an ad plan under Ads first.</p>
                ) : (
                  <form
                    onSubmit={send(
                      `${base}/${reel.id}/ad`,
                      "Added. Launch the plan under Ads.",
                    )}
                  >
                    <label>
                      Add to the plan
                      <select name="plan_id">
                        {ready.map((p) => (
                          <option key={p.id} value={p.id}>
                            {new Date(p.created_at).toLocaleDateString()}{" "}
                            {p.content?.offer}
                          </option>
                        ))}
                      </select>
                    </label>
                    <label>
                      Text above the video
                      <textarea
                        name="primary_text"
                        required
                        maxLength={500}
                        rows={3}
                      />
                    </label>
                    <label>
                      Headline
                      <input name="headline" required maxLength={40} />
                    </label>
                    <label>
                      Short description
                      <input name="description" required maxLength={30} />
                    </label>
                    <button>Add to the plan</button>
                  </form>
                )}
              </details>
            </>
          )}
          <Owner>
            <button
              onClick={() => {
                if (window.confirm(`Remove the reel for ${reel.title}?`))
                  void run(() => call(`${base}/${reel.id}/discard`, "POST"));
              }}
            >
              Remove
            </button>
          </Owner>
        </section>
      ))}
    </main>
  );
}
