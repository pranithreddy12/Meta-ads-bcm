"use client";

import { useAuth } from "@clerk/nextjs";
import { useCallback } from "react";

/** Calls the API as the signed-in person. A refusal carries the API's own reason. */
export function useApi() {
  const { isLoaded, isSignedIn, getToken } = useAuth();
  const call = useCallback(
    async <T,>(path: string, method = "GET", body?: unknown): Promise<T> => {
      const response = await fetch(`/api/${path}`, {
        method,
        headers: {
          "Content-Type": "application/json",
          Authorization: `Bearer ${await getToken()}`,
        },
        body: body === undefined ? undefined : JSON.stringify(body),
      });
      const text = await response.text();
      const data = text ? JSON.parse(text) : null;
      if (!response.ok) {
        const detail = typeof data?.detail === "string" ? data.detail : null;
        throw new Error(detail ?? `Request failed (${response.status})`);
      }
      return data as T;
    },
    [getToken],
  );
  return { isLoaded, isSignedIn, call };
}
