import { defineConfig, devices } from "@playwright/test";

/**
 * Playwright E2E config for CC Intelligence frontend.
 *
 * NUM-624 specs (e2e/num399-flow.spec.ts) mock the backend entirely via
 * page.route() and require only a running Next server. The webServer block
 * below boots one and sets the env vars needed for the Google OAuth button
 * to render and the API base URL to stay on the same origin.
 *
 * CI runs a production build (`next build && next start`) so the prod CSP
 * from next.config.mjs is exercised — Next dev mode requires 'unsafe-eval'
 * for React Refresh, which the prod CSP intentionally forbids. Booting
 * dev-mode in CI silently breaks hydration on every spec (NUM-731/NUM-735
 * Option B). Local runs keep `next dev` for the fast iteration loop.
 *
 * Legacy specs (e2e/auth.spec.ts) hit a real backend and self-skip when
 * E2E_EMAIL / E2E_PASSWORD aren't set.
 */
const isCI = !!process.env.CI;

export default defineConfig({
  testDir: "./e2e",
  fullyParallel: true,
  forbidOnly: isCI,
  retries: isCI ? 2 : 0,
  workers: isCI ? 1 : undefined,
  reporter: isCI ? [["html"], ["github"]] : "html",
  use: {
    baseURL: process.env.PLAYWRIGHT_BASE_URL ?? "http://localhost:3000",
    trace: "on-first-retry",
    screenshot: "only-on-failure",
  },
  projects: [
    {
      name: "chromium",
      use: { ...devices["Desktop Chrome"] },
    },
  ],
  webServer: process.env.PLAYWRIGHT_BASE_URL
    ? undefined
    : {
        command: isCI ? "npm run start:e2e" : "npm run dev",
        url: "http://localhost:3000",
        reuseExistingServer: !isCI,
        timeout: isCI ? 240_000 : 120_000,
        env: {
          NEXT_PUBLIC_API_URL: "",
          NEXT_PUBLIC_GOOGLE_OAUTH_ENABLED: "true",
        },
      },
});
