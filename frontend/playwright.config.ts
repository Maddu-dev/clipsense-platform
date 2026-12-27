import { defineConfig, devices } from '@playwright/test';

const backendDir = '../backend';
const backendEnv = {
  DATABASE_URL: 'postgresql+asyncpg://clipsense:clipsense@localhost:5432/clipsense',
  REDIS_URL: 'redis://localhost:6379/0',
  EMBEDDING_PROVIDER: 'hashing',
  WORKER_MODE: 'mock',
  LIVE_GPU_ENABLED: 'false',
  LOCAL_STORAGE_DIR: './artifacts/storage',
};

export default defineConfig({
  testDir: './e2e',
  fullyParallel: false,
  workers: 1,
  retries: process.env.CI ? 1 : 0,
  reporter: [['list'], ['html', { open: 'never' }]],
  use: {
    baseURL: process.env.E2E_BASE_URL || 'http://localhost:4173',
    trace: 'on-first-retry',
    screenshot: 'only-on-failure',
  },
  projects: [{ name: 'chromium', use: { ...devices['Desktop Chrome'] } }],
  // With E2E_BASE_URL set, connect to an externally managed stack instead.
  webServer: process.env.E2E_BASE_URL
    ? []
    : [
        {
          // Migrate and seed first so the run is reproducible from a fresh database.
          command:
            '.venv/bin/alembic upgrade head && .venv/bin/python -m scripts.seed && ' +
            '.venv/bin/uvicorn app.main:app --host 127.0.0.1 --port 8000',
          cwd: backendDir,
          url: 'http://127.0.0.1:8000/healthz',
          reuseExistingServer: !process.env.CI,
          env: backendEnv,
          timeout: 180_000,
        },
        {
          command: '.venv/bin/python -m worker.runner',
          cwd: backendDir,
          // /readyz only returns 200 once the model is warm, and the first
          // heartbeat row is written right after that.
          url: 'http://127.0.0.1:8011/readyz',
          reuseExistingServer: !process.env.CI,
          env: { ...backendEnv, WORKER_HTTP_PORT: '8011', WORKER_ID: 'e2e-worker' },
          timeout: 180_000,
        },
        {
          command: 'npm run build && npx vite preview --host 127.0.0.1 --port 4173',
          url: 'http://127.0.0.1:4173',
          reuseExistingServer: !process.env.CI,
          timeout: 180_000,
        },
      ],
});
