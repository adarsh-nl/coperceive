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
    // src/viewer/agentPalette.ts imports the palette the Python exports also read. That
    // one file is outside this folder, so the dev server has to be told it may serve it.
    fs: { allow: [".", "../coperceive/agent_palette.json"] },
  },
});
