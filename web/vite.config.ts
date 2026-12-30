import { defineConfig } from "vite";
import react from "@vitejs/plugin-react";

// 开发时把 /api 代理到控制台后端（uv run python -m api.web_console）。
export default defineConfig(({ mode }) => ({
  base: mode === "pages" ? "./" : "/",
  build: { outDir: mode === "pages" ? "dist-pages" : "dist" },
  plugins: [react()],
  server: { port: 5173, proxy: mode === "pages" ? undefined : { "/api": { target: "http://127.0.0.1:8010", changeOrigin: true } } },
}));
