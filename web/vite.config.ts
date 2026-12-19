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

/** The API origin the page's Content-Security-Policy allows by default. */
const DEPLOYED_API = "https://pixolm0ztg.execute-api.ap-southeast-2.amazonaws.com";

/**
 * Keep the policy's connect-src in step with the API the bundle is built against.
 *
 * index.html carries the deployed origin, which is what the published page needs. A
 * build that points somewhere else (a local Plan B server, the QA harness) would
 * otherwise ship a page whose policy forbids the very API its bundle calls, and every
 * request would be refused by the browser before it left. Rewriting the one origin at
 * build time is what lets the policy be tested against a real page instead of only
 * being read.
 */
function policyOrigin(values: Record<string, string>): Plugin {
  const raw = (values.VITE_API_BASE_URL ?? "").trim();
  let origin = DEPLOYED_API;
  if (raw) {
    try {
      origin = new URL(raw).origin;
    } catch {
      origin = DEPLOYED_API;
    }
  }
  return {
    name: "solar-clerk-csp-api-origin",
    transformIndexHtml(html) {
      const wanted = "connect-src 'self' " + DEPLOYED_API;
      if (origin === DEPLOYED_API || !html.includes(wanted)) return html;
      return html.replace(wanted, "connect-src 'self' " + origin);
    },
  };
}

export default defineConfig(({ mode }) => {
  const values = loadEnv(mode, process.cwd(), "VITE_");
  return {
    base: "./",
    plugins: [runtimeEnv(values), policyOrigin(values)],
  };
});
