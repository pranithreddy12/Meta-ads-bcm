"use client";

import { useAuth } from "@clerk/nextjs";
import { useCallback } from "react";

/** Calls the API as the signed-in person. A refusal carries the API's own reason. */
export function useApi() {
  const { isLoaded, isSignedIn, getToken } = useAuth();
  const call = useCallback(
    async <T>(path: string, method = "GET", body?: unknown): Promise<T> => {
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
        const said = data?.detail;
        const detail = Array.isArray(said)
          ? said.map((d: { msg: string }) => d.msg.replace("Value error, ", "")).join("; ")
          : typeof said === "string" ? said : null;
        throw new Error(detail ?? `Request failed (${response.status})`);
      }
      return data as T;
    },
    [getToken],
  );
  /** For files: images need the sign-in header, so a plain <img src> cannot fetch them. */
  const blob = useCallback(
    async (path: string): Promise<Blob> => {
      const response = await fetch(`/api/${path}`, {
        headers: { Authorization: `Bearer ${await getToken()}` },
      });
      if (!response.ok) throw new Error(`Request failed (${response.status})`);
      return response.blob();
    },
    [getToken],
  );
  const upload = useCallback(
    async (path: string, file: File) => {
      const response = await fetch(`/api/${path}`, {
        method: "PUT",
        headers: { Authorization: `Bearer ${await getToken()}` },
        body: file,
      });
      if (!response.ok)
        throw new Error(
          (await response.json().catch(() => null))?.detail ?? "Upload failed",
        );
    },
    [getToken],
  );
  return { isLoaded, isSignedIn, call, blob, upload };
}
