import react from "@vitejs/plugin-react";
import type { Plugin } from "vite";
import { defineConfig } from "vitest/config";

import { createProxy, loadProxyConfig } from "./server/proxy.ts";

/**
 * Serves /agent/* and /gate/* through the console's own proxy (see
 * server/proxy.ts) instead of Vite's generic one: the proxy adds credentials,
 * so it forwards only an allowlist of routes and only same-origin requests.
 */
function consoleProxy(): Plugin {
  return {
    name: "atp-console-proxy",
    configureServer(server) {
      server.middlewares.use(createProxy(loadProxyConfig(process.env)));
    },
    configurePreviewServer(server) {
      server.middlewares.use(createProxy(loadProxyConfig(process.env)));
    },
  };
}

export default defineConfig({
  plugins: [react(), consoleProxy()],
  // Loopback only, and no CORS: the proxy holds the owner's credential.
  server: { host: "127.0.0.1", port: 5173, strictPort: true, cors: false },
  preview: { host: "127.0.0.1", port: 5173, strictPort: true, cors: false },
  build: { sourcemap: false },
  test: {
    environment: "node",
    include: ["src/**/*.test.{ts,tsx}", "server/**/*.test.ts"],
    restoreMocks: true,
    unstubGlobals: true,
  },
});
