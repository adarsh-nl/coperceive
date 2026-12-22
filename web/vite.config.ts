import react from "@vitejs/plugin-react";
import { defineConfig } from "vite";

export default defineConfig({
  plugins: [react()],
  base: "./",
  build: {
    outDir: "../coperceive/app/static",
    emptyOutDir: true,
  },
  server: {
    host: "127.0.0.1",
    port: 8741,
    strictPort: true,
    // src/viewer/agentPalette.ts imports the palette the Python exports also read. This
    // lets the dev server serve that one file outside this folder; whether the entry is
    // required was not checked on a running dev server.
    fs: { allow: [".", "../coperceive/agent_palette.json"] },
  },
});
