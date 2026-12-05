import path from "node:path"
import tailwindcss from "@tailwindcss/vite"
import react from "@vitejs/plugin-react"
import { defineConfig } from "vite"

// `npm run build` writes the app into the Python package, which serves it at http://127.0.0.1:8765.
// `npm run dev` runs a hot-reloading UI on :5173 that forwards /api to the Python server.
export default defineConfig({
  plugins: [react(), tailwindcss()],
  base: "/static/",
  resolve: { alias: { "@": path.resolve(__dirname, "./src") } },
  build: { outDir: "../infocollector/dashboard/static", emptyOutDir: true },
  server: {
    port: 5173,
    proxy: { "/api": { target: "http://127.0.0.1:8765", changeOrigin: true } },
  },
})
