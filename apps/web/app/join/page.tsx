"use client";

import { SignInButton } from "@clerk/nextjs";
import { useRouter } from "next/navigation";
import { useState } from "react";
import { useApi } from "../useApi";

/** Where a staff invite link lands. The token is after the #. */
export default function Join() {
  const { isLoaded, isSignedIn, call } = useApi();
  const router = useRouter();
  const [message, setMessage] = useState("");

  if (!isLoaded) return <p>Loading…</p>;

  async function accept() {
    try {
      const token = window.location.hash.slice(1);
      const { id } = await call<{ id: string }>("invites/accept", "POST", { token });
      router.push(`/t/${id}/leads`);
    } catch (e) {
      setMessage((e as Error).message);
    }
  }

  return (
    <main>
      <h1>Join a business</h1>
      {message && <p role="alert">{message}</p>}
      {isSignedIn ? (
        <button onClick={() => void accept()}>Join</button>
      ) : (
        <>
          <p>Sign in, or make an account, then press Join.</p>
          {/* In a window over this page, so the link's token is not lost on the way back. */}
          <SignInButton mode="modal" />
        </>
      )}
    </main>
  );
}
