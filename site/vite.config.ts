import { copyFileSync, writeFileSync } from "node:fs";
import { defineConfig, type Plugin } from "vite";
import react from "@vitejs/plugin-react";
import { slimRelease } from "./src/download/assets.ts";
import { leaderboardPage } from "./vite-leaderboard.ts";

/**
 * GitHub Pages files: dist/404.html (a copy of the landing page) and dist/.nojekyll. Written in
 * `writeBundle`, which runs only after this build wrote dist/. In `closeBundle` they also ran
 * after a failed build, where Vite closes the bundle without the error, and the failed copy of
 * a dist/index.html that was never written replaced the build's own error.
 */
function pagesExtras(): Plugin {
  return {
    name: "pages-extras",
    apply: "build",
    writeBundle() {
      copyFileSync("dist/index.html", "dist/404.html");
      writeFileSync("dist/.nojekyll", "");
    },
  };
}

const LATEST = "https://api.github.com/repos/adarsh-nl/coperceive/releases/latest";

/** Build-time release. A failed fetch leaves null and the page asks GitHub itself. */
async function embeddedRelease(): Promise<string> {
  try {
    const response = await fetch(LATEST, {
      headers: { Accept: "application/vnd.github+json", "User-Agent": "coperceive-site" },
      signal: AbortSignal.timeout(8000),
    });
    if (!response.ok) return "null";
    return JSON.stringify(slimRelease(await response.json()));
  } catch {
    return "null";
  }
}

export default defineConfig(async () => ({
  base: "/coperceive/",
  define: { __COPERCEIVE_RELEASE__: await embeddedRelease() },
  plugins: [react(), pagesExtras(), leaderboardPage()],
  server: { port: 5173, host: true },
  preview: { host: true, port: 4173 },
  build: {
    target: "es2022",
    sourcemap: false,
    rollupOptions: {
      input: {
        main: "index.html",
        tour: "tour.html",
      },
    },
    modulePreload: {
      resolveDependencies(_filename, deps) {
        return deps.filter(
          (dep) => !dep.includes("RealClip") && !dep.includes("three") && !dep.includes("ProductTour"),
        );
      },
    },
  },
}));
