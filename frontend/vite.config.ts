import { defineConfig } from "vite";
import react from "@vitejs/plugin-react";

// In development (`npm run dev`, port 5173) API calls are proxied to FastAPI on port 8000.
// In production FastAPI serves the built files from frontend/dist, so everything is one origin.
export default defineConfig({
  plugins: [react()],
  server: {
    proxy: {
      "/api": "http://127.0.0.1:8000",
      "/health": "http://127.0.0.1:8000",
    },
  },
});
