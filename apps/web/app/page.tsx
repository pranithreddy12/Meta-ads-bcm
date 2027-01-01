"use client";

import { SignInButton } from "@clerk/nextjs";
import { useRouter } from "next/navigation";
import { useEffect, useState, type FormEvent } from "react";
import { useApi } from "./useApi";

export default function Home() {
  const { isLoaded, isSignedIn, call } = useApi();
  const router = useRouter();
  const [message, setMessage] = useState("");
  const [mine, setMine] = useState<{ id: string; name: string }[]>([]);

  useEffect(() => {
    if (!isSignedIn) return;
    call<{ id: string; name: string }[]>("tenants")
      .then(setMine)
      .catch((e: Error) => setMessage(e.message));
  }, [isSignedIn, call]);

  if (!isLoaded) return <p>Loading…</p>;
  if (!isSignedIn) return <SignInButton />;

  async function create(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    const form = new FormData(event.currentTarget);
    try {
      const { id } = await call<{ id: string }>("tenants", "POST", {
        name: form.get("name"),
        currency: String(form.get("currency")).toUpperCase(),
        timezone: form.get("timezone"),
      });
      for (const product of ["meta_ads", "followup"]) {
        await call(`tenants/${id}/products/${product}`, "POST");
      }
      router.push(`/t/${id}/onboarding`);
    } catch (e) {
      setMessage((e as Error).message);
    }
  }

  return (
    <main>
      {mine.length > 0 && (
        <>
          <h1>Your businesses</h1>
          <ul>
            {mine.map((t) => <li key={t.id}><a href={`/t/${t.id}`}>{t.name}</a></li>)}
          </ul>
        </>
      )}
      <h2>Set up a business</h2>
      {message && <p role="alert">{message}</p>}
      <form onSubmit={create}>
        <label>Business name <input name="name" required maxLength={200} /></label>
        <label>Currency <input name="currency" required placeholder="INR" pattern="[A-Za-z]{3}" /></label>
        <label>Timezone <input name="timezone" required defaultValue={Intl.DateTimeFormat().resolvedOptions().timeZone} /></label>
        <button>Create</button>
      </form>
    </main>
  );
}
