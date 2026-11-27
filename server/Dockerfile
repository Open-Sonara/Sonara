# syntax=docker/dockerfile:1.7
# Sonara server image: provides `sonara api`, `sonara worker` and `sonara scheduler`.

ARG PYTHON_VERSION=3.12

FROM python:${PYTHON_VERSION}-slim-bookworm AS builder
COPY --from=ghcr.io/astral-sh/uv:0.11.2 /uv /usr/local/bin/uv
ENV UV_COMPILE_BYTECODE=1 \
    UV_LINK_MODE=copy \
    UV_PYTHON_DOWNLOADS=never \
    UV_PROJECT_ENVIRONMENT=/opt/venv
WORKDIR /app
# Dependencies first for layer caching.
COPY pyproject.toml uv.lock README.md ./
RUN --mount=type=cache,target=/root/.cache/uv uv sync --frozen --no-dev --no-install-project
COPY alembic.ini ./
COPY migrations ./migrations
COPY sonara ./sonara
RUN --mount=type=cache,target=/root/.cache/uv uv sync --frozen --no-dev


FROM python:${PYTHON_VERSION}-slim-bookworm AS runtime
ARG VERSION=dev
LABEL org.opencontainers.image.title="sonara-server" \
      org.opencontainers.image.description="Sonara API, background worker and scheduler" \
      org.opencontainers.image.authors="Zoey Hart" \
      org.opencontainers.image.vendor="Zoey Hart" \
      org.opencontainers.image.licenses="AGPL-3.0-or-later" \
      org.opencontainers.image.source="https://github.com/Open-Sonara/Sonara" \
      org.opencontainers.image.version="${VERSION}"

RUN apt-get update \
 && apt-get install -y --no-install-recommends tini ffmpeg libchromaprint-tools \
 && rm -rf /var/lib/apt/lists/* \
 && groupadd --gid 1000 sonara \
 && useradd --uid 1000 --gid sonara --home-dir /app --no-create-home --shell /usr/sbin/nologin sonara \
 && mkdir -p /data /downloads /music \
 && chown sonara:sonara /data /downloads

ENV PATH="/opt/venv/bin:${PATH}" \
    PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    SONARA_DATA_DIR=/data \
    SONARA_DOWNLOADS_DIR=/downloads \
    SONARA_LIBRARY_BASES=/music \
    PUID=1000 \
    PGID=1000

COPY --from=builder /opt/venv /opt/venv
COPY --from=builder /app /app
COPY docker-entrypoint.sh /usr/local/bin/docker-entrypoint.sh
RUN chmod 0755 /usr/local/bin/docker-entrypoint.sh
WORKDIR /app

EXPOSE 8000
VOLUME ["/data", "/downloads"]
STOPSIGNAL SIGTERM
ENTRYPOINT ["tini", "--", "docker-entrypoint.sh"]
CMD ["api"]
