import { ClerkProvider, UserButton } from "@clerk/nextjs";
import type { ReactNode } from "react";
import "./globals.css";

export const metadata = { title: "Autopilot" };
export const dynamic = "force-dynamic";

export default function Layout({ children }: { children: ReactNode }) {
  return (
    <ClerkProvider>
      <html lang="en">
        <body>
          {/* Who is signed in, and the way to sign out. Shows nothing when signed out. */}
          <div className="account"><UserButton showName /></div>
          {children}
        </body>
      </html>
    </ClerkProvider>
  );
}
