import type { NextConfig } from "next";
import { PHASE_DEVELOPMENT_SERVER } from "next/constants";

// The production build is a static export (frontend/out) that the Python
// server serves next to its API: one process, one origin, so the session
// cookie and the login limits work as if there were no separate frontend.
// `next dev` runs on its own port and passes /api on to the Python server,
// which must be started with --dev-origin http://localhost:3000.
export default function config(phase: string): NextConfig {
  const shared: NextConfig = { trailingSlash: true, reactStrictMode: true };
  if (phase === PHASE_DEVELOPMENT_SERVER) {
    const api = process.env.API_ORIGIN ?? "http://127.0.0.1:8000";
    return {
      ...shared,
      // The API has no trailing slashes; without this Next redirects every call to one.
      skipTrailingSlashRedirect: true,
      rewrites: async () => [{ source: "/api/:path*", destination: `${api}/api/:path*` }],
    };
  }
  return { ...shared, output: "export" };
}
