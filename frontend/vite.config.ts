import tailwindcss from "@tailwindcss/vite";
import react from "@vitejs/plugin-react";
import { defineConfig } from "vite";

export function localFrontendOrigin(request: { socket?: { localPort?: number } }): string | undefined {
  const port = request.socket?.localPort;
  if (port !== 5173 && port !== 5175) return undefined;
  return `http://localhost:${port}`;
}

export default defineConfig({
  plugins: [react(), tailwindcss()],
  css: { postcss: { plugins: [] } },
  envPrefix: ["VITE_API_BASE_URL"],
  server: {
    host: "localhost",
    port: 5173,
    allowedHosts: ["reliable-grueling-aorta.ngrok-free.dev"],
    strictPort: true,
    proxy: {
      "/auth": {
        target: "http://localhost:8000",
        changeOrigin: false,
        configure(proxy) {
          proxy.on("proxyReq", (proxyRequest, request) => {
            if (!proxyRequest.hasHeader("origin")) {
              const origin = localFrontendOrigin(request);
              if (origin) proxyRequest.setHeader("Origin", origin);
            }
          });
        },
      },
      "/api": { target: "http://localhost:8000", changeOrigin: false },
    },
  },
});
