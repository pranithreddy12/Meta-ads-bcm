"use client";

import { SignInButton } from "@clerk/nextjs";
import { useParams } from "next/navigation";
import { useCallback, useEffect, useState, type FormEvent } from "react";
import { useApi } from "../../../useApi";
import { Owner } from "../role";

type Post = {
  id: string;
  source: "ai" | "user";
  reel_id: string | null;
  body: string;
  publish_at: string;
  status: string;
  error: string | null;
  reactions: number | null;
  comments: number | null;
};
type Inbox = {
  last_week: number;
  conversations: {
    updated_at: string;
    messages: { text: string; from_you: boolean; at: string }[];
  }[];
};
type Posts = {
  has_plan: boolean;
  writing: string | null;
  error: string | null;
  live: boolean;
  blocked: string | null;
  posts: Post[];
};

export default function PostsPage() {
  const { tenantId } = useParams<{ tenantId: string }>();
  const { isLoaded, isSignedIn, call } = useApi();
  const base = `tenants/${encodeURIComponent(tenantId)}/posts`;
  const [data, setData] = useState<Posts | null>(null);
  const [message, setMessage] = useState("");
  const [inbox, setInbox] = useState<Inbox | null>(null);
  const [saving, setSaving] = useState(false);

  const run = useCallback(
    async (work?: () => Promise<unknown>, done = "") => {
      if (work) setMessage("");
      try {
        await work?.();
        setData(await call<Posts>(base));
        if (done) setMessage(done);
        return true;
      } catch (e) {
        setMessage((e as Error).message);
        return false;
      }
    },
    [base, call],
  );

  useEffect(() => {
    if (isSignedIn) void run();
  }, [isSignedIn, run]);

  const busy = ["wanted", "working"].includes(data?.writing ?? "");
  useEffect(() => {
    if (!busy) return;
    const timer = setInterval(() => void run(), 15_000);
    return () => clearInterval(timer);
  }, [busy, run]);

  if (!isLoaded) return <p>Loading…</p>;
  if (!isSignedIn) return <SignInButton />;
  if (!data) return message ? <p role="alert">{message}</p> : <p>Loading…</p>;

  async function add(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    const form = event.currentTarget;
    const values = new FormData(form);
    const publish_at = new Date(String(values.get("when"))).toISOString();
    const body = { body: String(values.get("body")), publish_at };
    setSaving(true); // a second click would make a second post
    if (await run(() => call(base, "POST", body), "Post scheduled."))
      form.reset();
    setSaving(false);
  }

  function approve(event: FormEvent<HTMLFormElement>, id: string) {
    event.preventDefault();
    const body = String(new FormData(event.currentTarget).get("body"));
    void run(
      () => call(`${base}/${id}/approve`, "POST", { body }),
      "Post scheduled.",
    );
  }

  return (
    <main>
      <h1>Posts</h1>
      {message && <p role="status">{message}</p>}
      {data.blocked && (
        <p role="alert">Posts are not going out: {data.blocked}.</p>
      )}
      {!data.live && (
        <p role="note">
          Test mode: posts go to a pretend Page, not to Facebook.
        </p>
      )}

      <h2>Write your own</h2>
      <Owner>
        <form onSubmit={(e) => void add(e)}>
          <label>
            Post
            <textarea name="body" required maxLength={1500} rows={4} />
          </label>
          <label>
            When (your computer&apos;s time)
            <input name="when" type="datetime-local" required />
          </label>
          <button disabled={saving}>Schedule</button>
        </form>
      </Owner>

      <h2>From your plan</h2>
      <p>
        AI writes one post for each message in your plan. Nothing goes out until
        you approve it, unless your business is on autopilot and you have
        launched ads yourself. Then Claude may approve them.
      </p>
      {busy && <p role="status">Writing your posts.</p>}
      {data.writing === "failed" && (
        <p role="alert">The last try did not work: {data.error}.</p>
      )}
      <Owner>
        <button
          disabled={busy || !data.has_plan}
          onClick={() => void run(() => call(`${base}/write`, "POST"))}
        >
          Write posts from my plan
        </button>
      </Owner>
      {!data.has_plan && <p>Choose a plan under Strategy first.</p>}

      <h2>Messages to your Page</h2>
      <p>
        Read from Facebook when you ask. We do not keep them. Reply in your Page
        inbox.
      </p>
      <Owner>
        <button
          onClick={() =>
            void run(async () =>
              setInbox(
                await call<Inbox>(
                  `tenants/${encodeURIComponent(tenantId)}/messages`,
                ),
              ),
            )
          }
        >
          Read recent messages
        </button>
      </Owner>
      {inbox && (
        <>
          <p>
            {inbox.last_week} of the latest {inbox.conversations.length}{" "}
            conversations had a message from someone in the last seven days.
          </p>
          {inbox.conversations.map((c, i) => (
            <ul key={i}>
              {[...c.messages].reverse().map((m, n) => (
                <li key={n}>
                  <strong>{m.from_you ? "You" : "Them"}</strong>,{" "}
                  {new Date(m.at).toLocaleString()}: {m.text || "(no text)"}
                </li>
              ))}
            </ul>
          ))}
        </>
      )}

      <h2>Your posts</h2>
      {data.posts.length === 0 && <p>No posts yet.</p>}
      {data.posts.map((p) => (
        <section key={p.id}>
          <h3>
            {new Date(p.publish_at).toLocaleString()} ·{" "}
            {p.status === "unknown" ? "check your Page" : p.status}
            {p.source === "ai" ? " · written by AI" : ""}
            {p.reel_id ? " · with a reel" : ""}
            {p.reactions !== null &&
              ` · ${p.reactions} reactions, ${p.comments} comments`}
          </h3>
          {p.status === "draft" ? (
            <Owner>
              <form onSubmit={(e) => approve(e, p.id)}>
                <textarea
                  name="body"
                  aria-label="Post text"
                  defaultValue={p.body}
                  required
                  maxLength={1500}
                  rows={5}
                />
                <button>Approve</button>
              </form>
            </Owner>
          ) : (
            <p style={{ whiteSpace: "pre-wrap" }}>{p.body}</p>
          )}
          {p.error && <p role="alert">{p.error}</p>}
          {["draft", "scheduled"].includes(p.status) && (
            <Owner>
              <button
                onClick={() =>
                  void run(
                    () => call(`${base}/${p.id}/cancel`, "POST"),
                    "Post removed.",
                  )
                }
              >
                Remove
              </button>
            </Owner>
          )}
        </section>
      ))}
    </main>
  );
}
