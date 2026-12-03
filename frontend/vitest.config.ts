import { defineConfig } from "vitest/config";
import path from "node:path";

// NUM-1591: fast, hermetic unit tests for the crash-safe recording store and
// its resumable-upload logic. Kept separate from the Playwright e2e suite
// (e2e/*.spec.ts) — these run against fake-indexeddb in Node, no browser or
// backend required.
export default defineConfig({
  test: {
    environment: "node",
    include: ["app/**/*.test.ts"],
    setupFiles: ["./vitest.setup.ts"],
  },
  resolve: {
    alias: { "@": path.resolve(__dirname, ".") },
  },
});
