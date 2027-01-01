import tailwindcss from "@tailwindcss/vite";
import react from "@vitejs/plugin-react";
import { defineConfig } from "vite";

export default defineConfig({
  plugins: [react(), tailwindcss()],
  clearScreen: false,
  // Tauri expects this exact address (see devUrl in tauri.conf.json).
  server: { host: "127.0.0.1", port: 1420, strictPort: true, watch: { ignored: ["**/src-tauri/**"] } },
  // The oldest web views that Tauri supports on macOS 11 and Windows.
  build: { target: ["es2022", "safari15", "chrome105"] },
});
