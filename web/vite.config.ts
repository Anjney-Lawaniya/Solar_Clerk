// Solar_Clerk/web/vite.config.ts
// npm run build -> web/dist, published by GitHub Pages at /Solar_Clerk/
import { defineConfig, loadEnv, type Plugin } from "vite";

/**
 * GitHub Pages serves this repository as a project site at /Solar_Clerk/, so every URL
 * the built page asks for must be relative to that folder, not to the domain root.
 * `base: "./"` covers the asset links Vite writes into index.html.
 *
 * The replay URL is the exception. src/contracts.ts reads `import.meta.env.BASE_URL`
 * at run time through a cast (`viteEnv()`), so the expression survives into the bundle
 * and a static host has no env object for it. Substituting the same base keeps
 * `./replay.json` resolving to /Solar_Clerk/replay.json. VITE_API_BASE_URL still wins
 * when a build supplies it, so the same build can point at a deployed API.
 */
function runtimeEnv(values: Record<string, string>): Plugin {
  const env = {
    BASE_URL: "./",
    VITE_API_BASE_URL: values.VITE_API_BASE_URL ?? "",
  };
  return {
    name: "solar-clerk-runtime-env",
    apply: "build",
    renderChunk(code) {
      if (!code.includes("import.meta.env")) return null;
      return { code: code.replaceAll("import.meta.env", JSON.stringify(env)), map: null };
    },
  };
}

export default defineConfig(({ mode }) => {
  const values = loadEnv(mode, process.cwd(), "VITE_");
  return {
    base: "./",
    plugins: [runtimeEnv(values)],
  };
});
