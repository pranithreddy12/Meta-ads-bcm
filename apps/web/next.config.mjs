// The browser talks only to this origin; /api is forwarded to FastAPI, so no CORS is needed.
const api = process.env.API_URL ?? "http://localhost:8000";

export default {
  experimental: { proxyTimeout: 600_000 }, // a large clip takes longer than the 30 s default
  rewrites: async () => [{ source: "/api/:path*", destination: `${api}/:path*` }],
};
