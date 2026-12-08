import react from "@vitejs/plugin-react";
import { defineConfig } from "vitest/config";
import { localChartJs } from "./local-chart.mjs";

// The gateway serves the build from ml/public; `npm run dev` proxies the API to it.
export default defineConfig({
  plugins: [react(), localChartJs()],
  build: { outDir: "../ml/public", emptyOutDir: true, sourcemap: false, chunkSizeWarningLimit: 4000 },
  server: {
    port: 5173,
    proxy: { "/api": "http://localhost:3015", "/auth": "http://localhost:3015" },
  },
  test: { environment: "jsdom", globals: false },
});
