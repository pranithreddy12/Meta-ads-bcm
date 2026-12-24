"use client";

import { SignInButton } from "@clerk/nextjs";
import { useRouter } from "next/navigation";
import { useState, type FormEvent } from "react";
import { useApi } from "./useApi";

export default function Home() {
  const { isLoaded, isSignedIn, call } = useApi();
  const router = useRouter();
  const [message, setMessage] = useState("");

  if (!isLoaded) return <p>Loading…</p>;
  if (!isSignedIn) return <SignInButton />;

  async function create(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    const form = new FormData(event.currentTarget);
    try {
      const { id } = await call<{ id: string }>("tenants", "POST", {
        name: form.get("name"),
        currency: String(form.get("currency")).toUpperCase(),
        timezone: Intl.DateTimeFormat().resolvedOptions().timeZone,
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
      <h1>Set up your business</h1>
      <p>Already set up? Use the link to your dashboard.</p>
      {message && <p role="alert">{message}</p>}
      <form onSubmit={create}>
        <label>Business name <input name="name" required maxLength={200} /></label>
        <label>Currency <input name="currency" required defaultValue="AUD" pattern="[A-Za-z]{3}" /></label>
        <button>Create</button>
      </form>
    </main>
  );
}
