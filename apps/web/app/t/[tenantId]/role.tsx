"use client";

import { createContext, useContext, type ReactNode } from "react";

/** Null until the API has said. The API refuses staff either way: this only hides. */
export const OwnerContext = createContext<boolean | null>(null);
export const useOwner = () => useContext(OwnerContext);

/** Controls only the owner may use. */
export function Owner({ children }: { children: ReactNode }) {
  return useOwner() ? children : null;
}

/** A form staff may read but not send: fields are locked and its buttons are not shown. */
export function OwnerForms({ children }: { children: ReactNode }) {
  return (
    <fieldset className="plain" disabled={!useOwner()}>
      {children}
    </fieldset>
  );
}
