import { clerkMiddleware } from "@clerk/nextjs/server";

// The API checks every request's token itself; this only keeps Clerk's session fresh.
export default clerkMiddleware();

export const config = {
  matcher: ["/((?!_next|api|.*\\..*).*)"],
};
