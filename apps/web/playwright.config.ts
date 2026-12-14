// End-to-end run against the real local stack: Postgres (make up), Ollama with the pinned models,
// the API and the Vite dev server. Not part of CI (no model there): `make e2e`.
import { defineConfig } from '@playwright/test'

const API_PORT = 8010
const WEB_PORT = 5174

export default defineConfig({
  testDir: './e2e',
  timeout: 180_000,
  expect: { timeout: 90_000 },
  workers: 1,
  reporter: [['list']],
  use: {
    baseURL: `http://localhost:${WEB_PORT}`,
    channel: 'chrome', // the system Chrome: no browser download
    viewport: { width: 1440, height: 900 },
  },
  webServer: [
    {
      command: `uv run uvicorn --factory genai_platform.composition.api:create --port ${API_PORT}`,
      cwd: '../..',
      url: `http://127.0.0.1:${API_PORT}/healthz`,
      env: {
        ENV: 'local', // the development secrets exist only when ENV is explicitly local
        // the journeys assert a live answer, not one an earlier run left behind
        ANSWER_CACHE: process.env.ANSWER_CACHE ?? 'off',
        CACHE_NAMESPACE: `e2e-${Date.now()}:`,
        ANSWER_COLLECTION: process.env.E2E_COLLECTION ?? 'e2e-slice-02',
        DATABASE_URL: process.env.DATABASE_URL ?? 'postgresql://genai:local-dev-only@127.0.0.1:5432/genai',
      },
      timeout: 120_000,
      reuseExistingServer: false,
    },
    {
      command: `npx vite --port ${WEB_PORT} --strictPort`,
      url: `http://localhost:${WEB_PORT}`,
      env: { API_URL: `http://127.0.0.1:${API_PORT}` },
      reuseExistingServer: false,
    },
  ],
})
