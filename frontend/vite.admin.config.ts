import react from "@vitejs/plugin-react";
import { defineConfig } from "vite";

// The approver page (admin side only). `npm run admin` serves it on 127.0.0.1:5183 and proxies /api to the api's own
// port (8022), where the approver routes live; the public nginx on 5182 never serves it (the image copies dist/ only,
// and this build goes to dist-admin/).
const API = process.env.P2V2_API_URL ?? "http://127.0.0.1:8022";

export default defineConfig({
  plugins: [react()],
  server: {
    host: "127.0.0.1",
    port: 5183,
    strictPort: true,
    proxy: { "/api": { target: API } },
  },
  build: {
    outDir: "dist-admin",
    rollupOptions: { input: "admin.html" },
  },
});
