"use client";

import { SignInButton } from "@clerk/nextjs";
import { useParams } from "next/navigation";
import { useCallback, useEffect, useState, type FormEvent } from "react";
import { useApi } from "../../../useApi";
import { Owner } from "../role";

type Item = { id: string; kind: "photo" | "clip"; name: string; bytes: number; created_at: string };

export default function FilesPage() {
  const { tenantId } = useParams<{ tenantId: string }>();
  const { isLoaded, isSignedIn, call, blob, upload } = useApi();
  const base = `tenants/${encodeURIComponent(tenantId)}/media`;
  const [items, setItems] = useState<Item[] | null>(null);
  const [message, setMessage] = useState("");
  const [sending, setSending] = useState("");
  const [shown, setShown] = useState<{ id: string; url: string } | null>(null);

  const run = useCallback(
    async (work?: () => Promise<unknown>) => {
      try {
        await work?.();
        setItems(await call<Item[]>(base));
      } catch (e) {
        setMessage((e as Error).message);
      }
    },
    [base, call],
  );

  useEffect(() => {
    if (isSignedIn) void run();
  }, [isSignedIn, run]);

  useEffect(() => () => void (shown && URL.revokeObjectURL(shown.url)), [shown]);

  if (!isLoaded) return <p>Loading…</p>;
  if (!isSignedIn) return <SignInButton />;
  if (!items) return message ? <p role="alert">{message}</p> : <p>Loading…</p>;

  async function send(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    const form = event.currentTarget;
    const files = new FormData(form).getAll("files") as File[];
    const failed: string[] = [];
    for (const [index, file] of files.entries()) {
      setSending(`Uploading ${index + 1} of ${files.length}: ${file.name}`);
      try {
        await upload(`${base}?rights=true&name=${encodeURIComponent(file.name)}`, file);
      } catch (e) {
        failed.push(`${file.name}: ${(e as Error).message}`);
      }
    }
    setSending("");
    setMessage(failed.length ? failed.join(". ") : "Uploaded.");
    if (!failed.length) form.reset();
    await run();
  }

  const view = (id: string) =>
    run(async () => setShown({ id, url: URL.createObjectURL(await blob(`${base}/${id}`)) }));

  return (
    <main>
      <h1>Photos and clips</h1>
      <p>Your ads are made from these. Nothing here is published until you approve an ad.</p>
      {message && <p role="status">{message}</p>}

      <Owner>
        <form onSubmit={(e) => void send(e)}>
          <label>
            Photos (up to 25 MB) or clips (up to 200 MB)
            <input
              name="files"
              type="file"
              multiple
              required
              accept="image/png,image/jpeg,image/webp,video/mp4,video/quicktime,video/webm"
            />
          </label>
          <label>
            <input type="checkbox" required /> I may use these files, and everyone in them agreed to
            appear in our advertising.
          </label>
          <button disabled={sending !== ""}>Upload</button>
        </form>
      </Owner>
      {sending && <p role="status">{sending}</p>}

      {items.length === 0 && <p>No files yet.</p>}
      {items.map((item) => (
        <section key={item.id}>
          <h3>{item.name}</h3>
          <p>
            {item.kind} · {(item.bytes / 1_048_576).toFixed(1)} MB ·{" "}
            {new Date(item.created_at).toLocaleDateString()}
          </p>
          {shown?.id === item.id &&
            (item.kind === "photo" ? (
              <img src={shown.url} alt={item.name} style={{ maxWidth: "20rem" }} />
            ) : (
              <video src={shown.url} controls style={{ maxWidth: "20rem" }} />
            ))}
          <button onClick={() => void view(item.id)}>View</button>
          <Owner>
            <button
              onClick={() => {
                if (window.confirm(`Delete ${item.name}?`))
                  void run(() => call(`${base}/${item.id}`, "DELETE"));
              }}
            >
              Delete
            </button>
          </Owner>
        </section>
      ))}
    </main>
  );
}
