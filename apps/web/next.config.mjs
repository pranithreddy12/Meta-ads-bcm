// The browser talks only to this origin; /api is forwarded to FastAPI, so no CORS is needed.
const api = process.env.API_URL ?? "http://localhost:8000";

export default {
  rewrites: async () => [{ source: "/api/:path*", destination: `${api}/:path*` }],
};
