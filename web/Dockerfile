# syntax=docker/dockerfile:1.7
# Sonara web (Next.js standalone). Build context: ./web

ARG NODE_VERSION=24

# The dependencies and the build run on the machine doing the build ($BUILDPLATFORM), not under emulation: Next.js'
# build workers crash with "Illegal instruction" in QEMU's arm64. The standalone output is plain JavaScript (images
# are served unoptimized, so no native image library is needed at runtime), and only the runner stage is per platform.

# ---------------------------------------------------------------------------
# deps: install dependencies from the lockfile only
FROM --platform=$BUILDPLATFORM node:${NODE_VERSION}-alpine AS deps
WORKDIR /app
RUN apk add --no-cache libc6-compat \
 && corepack enable
COPY package.json pnpm-lock.yaml ./
RUN --mount=type=cache,id=pnpm-store,target=/root/.local/share/pnpm/store \
    corepack install && pnpm install --frozen-lockfile

# ---------------------------------------------------------------------------
# build: compile the standalone server
FROM --platform=$BUILDPLATFORM node:${NODE_VERSION}-alpine AS build
WORKDIR /app
ENV NEXT_TELEMETRY_DISABLED=1
RUN corepack enable
COPY --from=deps /app/node_modules ./node_modules
COPY . .
RUN corepack install && pnpm build

# ---------------------------------------------------------------------------
# runner: minimal runtime, non-root
FROM node:${NODE_VERSION}-alpine AS runner
WORKDIR /app
ENV NODE_ENV=production \
    PORT=3000 \
    HOSTNAME=0.0.0.0 \
    NEXT_TELEMETRY_DISABLED=1

COPY --from=build --chown=node:node /app/public ./public
COPY --from=build --chown=node:node /app/.next/standalone ./
COPY --from=build --chown=node:node /app/.next/static ./.next/static

USER node
EXPOSE 3000

HEALTHCHECK --interval=30s --timeout=5s --start-period=20s --retries=3 \
  CMD ["node", "-e", "fetch('http://127.0.0.1:' + (process.env.PORT || 3000) + '/healthz').then(r => process.exit(r.ok ? 0 : 1)).catch(() => process.exit(1))"]

CMD ["node", "server.js"]
