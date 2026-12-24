"use client";

import { useEffect } from "react";

/** Facebook sends people back here; the state starts with the business's id. */
export default function Connected() {
  useEffect(() => {
    const query = new URLSearchParams(window.location.search);
    const tenant = (query.get("state") ?? "").split(".")[0] ?? "";
    if (/^[0-9a-f-]{36}$/.test(tenant)) {
      window.location.replace(`/t/${tenant}/onboarding?${query}`);
    }
  }, []);
  return <p>Returning from Facebook…</p>;
}
