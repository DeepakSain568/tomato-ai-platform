import { defineConfig } from "vite";
import react from "@vitejs/plugin-react";

// Dev: UI on :5173, API calls proxied to the control plane (docker compose exposes it on :8001).
export default defineConfig({
  plugins: [react()],
  server: { proxy: { "/api": "http://localhost:8001" } },
});
