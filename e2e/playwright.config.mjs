import { defineConfig } from "@playwright/test";

export default defineConfig({
  testDir: ".",
  workers: 1,
  globalSetup: "./make-reports.mjs",
  use: { channel: process.env.CI ? undefined : "chrome" },
});
