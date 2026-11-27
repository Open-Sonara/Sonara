FROM caddy:2.10-alpine
ARG VERSION=dev
LABEL org.opencontainers.image.title="sonara-gateway" \
      org.opencontainers.image.description="Single-port HTTP gateway for Sonara" \
      org.opencontainers.image.authors="Zoey Hart" \
      org.opencontainers.image.vendor="Zoey Hart" \
      org.opencontainers.image.licenses="AGPL-3.0-or-later" \
      org.opencontainers.image.source="https://github.com/ScaredDonut/Sonara" \
      org.opencontainers.image.version="${VERSION}"
ENV XDG_CONFIG_HOME=/tmp/caddy/config XDG_DATA_HOME=/tmp/caddy/data
COPY Caddyfile /etc/caddy/Caddyfile
RUN caddy validate --config /etc/caddy/Caddyfile --adapter caddyfile
USER 1000:1000
EXPOSE 8080
HEALTHCHECK --interval=30s --timeout=5s --start-period=10s --retries=3 \
  CMD wget -q -O /dev/null http://127.0.0.1:8080/_gateway/health || exit 1
