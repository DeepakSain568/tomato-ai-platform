import { defineConfig } from "vite";
import react from "@vitejs/plugin-react";

// `npm run dev`: the UI on :5173, /api proxied to the control plane (published on :8001 by docker compose),
// /v1 and /healthz to the edge (:8080).
export default defineConfig({
  plugins: [react()],
  server: {
    port: 5173,
    proxy: {
      "/api": { target: process.env.CONTROL_PLANE_URL ?? "http://localhost:8001", changeOrigin: true },
      // gateway Swagger (/v1/docs) and health through the edge of a running compose stack
      "/v1": { target: process.env.GATEWAY_URL ?? "http://localhost:8080", changeOrigin: true },
      "/healthz": { target: process.env.GATEWAY_URL ?? "http://localhost:8080", changeOrigin: true },
    },
  },
  build: { outDir: "dist", sourcemap: false },
});