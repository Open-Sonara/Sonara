# Sonara web

The Sonara user interface: Next.js (App Router), React 19, TypeScript, Tailwind CSS v4, shadcn/ui (Radix), TanStack Query and Zustand. It is a client-rendered shell that talks to the API at `/api/v1` on the same origin. See `../ARCHITECTURE.md` §4 and `../docs/API.md`.

## Development

```sh
pnpm install
SONARA_API_URL=http://localhost:8000 pnpm dev   # proxies /api/* to the API (dev only)
```

In production the Caddy gateway routes `/api/*` to the API, so the web server has no rewrites.

## Scripts

| Script           | What it does                                              |
|------------------|-----------------------------------------------------------|
| `pnpm typecheck` | Generates route types, then `tsc --noEmit`                |
| `pnpm lint`      | ESLint                                                    |
| `pnpm test`      | Vitest unit tests (`src/**/*.test.ts(x)`)                 |
| `pnpm build`     | Production build (`output: "standalone"`)                 |
| `pnpm e2e`       | Playwright against a running deployment (`E2E_BASE_URL`, default `http://localhost:3000`) |

The e2e suite expects a fresh server: the `setup` project completes the first-run wizard, creating the administrator from `E2E_ADMIN_USERNAME` / `E2E_ADMIN_PASSWORD` (defaults in `e2e/helpers.ts`). Optional: `E2E_SETUP_TOKEN`, `E2E_LIBRARY_PATH`. Install browsers once with `pnpm exec playwright install chromium`. The server must read no registry, as on CI: start a composed stack with `SONARA_REGISTRY_URL=` (empty), because `docker-compose.yml` reads the official one otherwise.

## Layout

```
src/app          routes: (app) signed-in shell, setup, login, register, healthz, manifest
src/components   ui (shadcn + primitives), layout, player, setup, settings, auth
src/lib          api (typed client, errors, CSRF), auth (gate rules, provider), player, theme, utils
src/stores       Zustand stores: player (queue, persistence), ui
e2e              Playwright specs (not part of `pnpm test`)
```

## Container

`Dockerfile` builds a standalone image on `node:24-alpine` that runs as `node` on port 3000 with a `/healthz` healthcheck.
