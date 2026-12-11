import { defineConfig } from "vitest/config";

export default defineConfig({
  test: {
    include: ["tests/**/*.test.ts"],
    pool: "forks",
    // node:sqlite is built into Node 22 but needs this flag before Node 22.13.
    execArgv: ["--experimental-sqlite", "--no-warnings=ExperimentalWarning"],
  },
});
