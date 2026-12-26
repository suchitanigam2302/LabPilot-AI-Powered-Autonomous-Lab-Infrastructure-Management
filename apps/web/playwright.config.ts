import { defineConfig } from '@playwright/test'

// Needs the containers running. Set PLAYWRIGHT_CHANNEL=chrome or msedge to use
// an installed browser instead of downloading one.
export default defineConfig({
  testDir: 'e2e',
  timeout: 60_000,
  forbidOnly: !!process.env.CI,
  reporter: 'list',
  use: {
    actionTimeout: 10_000,
    baseURL: process.env.WEB_URL ?? 'http://localhost:5173',
    channel: process.env.PLAYWRIGHT_CHANNEL,
    locale: 'en-GB',
    timezoneId: 'Asia/Kolkata',
    screenshot: 'only-on-failure',
  },
})
