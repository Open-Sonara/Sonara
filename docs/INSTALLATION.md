# Installing Sonara

Sonara runs as a set of Docker containers. You need Docker Engine 24+ with the Compose plugin (or Docker Desktop, Portainer, Unraid, TrueNAS SCALE, Synology Container Manager).

> **Status:** Sonara is in early development (Phase 1). Published images appear on GitHub Container Registry once the first CI build completes. Until then you can build locally (see the end of this page).

## 1. Standard Linux / Docker Desktop

```bash
mkdir sonara && cd sonara
curl -fsSLO https://raw.githubusercontent.com/Open-Sonara/Sonara/main/docker-compose.yml
curl -fsSL  https://raw.githubusercontent.com/Open-Sonara/Sonara/main/.env.example -o .env
# Edit .env: set SONARA_DB_PASSWORD and the paths to your music
docker compose up -d
```

Open `http://<your-server>:8080` and follow the setup wizard:

1. **Administrator** — create the first account.
2. **Music library** — pick folders inside `/music` (your `SONARA_MUSIC_PATH`). Mark existing collections read-only; create an empty *managed* library for music Sonara acquires.
3. **Audio preferences** — formats, streaming quality, transcoding, organization template.
4. **Integrations** — optional providers and their availability.
5. **Background processing** — scan schedule, sync frequency, concurrency.
6. **Done** — review storage, services and integration status.

Check status at any time with `docker compose ps` (all services should become `healthy`).

## 2. Storage

| Host path (`.env`) | Container | Contents |
|--------------------|-----------|----------|
| `SONARA_MUSIC_PATH` | `/music` | Your music. Add `:ro` to the mount in `docker-compose.yml` for read-only. |
| `SONARA_DATA_PATH` | `/data` | Config and secret key, artwork, cache, backups. **Back this up.** |
| `SONARA_DOWNLOADS_PATH` | `/downloads` | Acquisition staging (temporary files). |
| named volume `postgres-data` | — | Database. Back it up with `docker compose exec postgres pg_dump -U sonara sonara > sonara.sql`. |

Multiple music locations: mount each under `/music` (e.g. `/mnt/disk1/music:/music/disk1` and `/mnt/disk2/flac:/music/flac:ro`) and add each folder in the wizard. To use bases other than `/music`, set `SONARA_LIBRARY_BASES` (comma-separated container paths).

## 3. Permissions (PUID / PGID)

Sonara's server containers drop root privileges and run as `PUID:PGID`. Files Sonara writes (data, downloads, managed libraries) are owned by that user. Sonara never changes ownership of your music folders.

| Platform | Typical values |
|----------|----------------|
| Unraid | `PUID=99`, `PGID=100` |
| Synology | the UID/GID of your DSM user (`id <user>` over SSH) |
| TrueNAS SCALE | `apps` user `568:568`, or your dataset owner |
| Linux | your user (`id -u`, `id -g`) |

A managed library must be writable by this user.

## 4. Reverse proxy

Sonara exposes one HTTP port (default 8080). Terminate TLS in your existing proxy and forward everything (including WebSockets) to it.

**Nginx Proxy Manager:** new proxy host → forward to `sonara-host:8080`, enable *Websockets Support*, request an SSL certificate, enable *Force SSL*.

**Traefik (labels on the gateway service):**
```yaml
    labels:
      - traefik.enable=true
      - traefik.http.routers.sonara.rule=Host(`music.example.com`)
      - traefik.http.routers.sonara.entrypoints=websecure
      - traefik.http.routers.sonara.tls.certresolver=letsencrypt
      - traefik.http.services.sonara.loadbalancer.server.port=8080
```

**Caddy:**
```
music.example.com {
    reverse_proxy sonara-host:8080
}
```

Set `SONARA_PUBLIC_URL=https://music.example.com`. If your proxy is not on a private network range, add its address to `SONARA_GATEWAY_TRUSTED_PROXIES` so client IPs (used for rate limiting and audit logs) are correct.

If the server is reachable from the internet **before** you finish the wizard, set `SONARA_SETUP_TOKEN` so nobody else can claim the administrator account.

## 5. Platform notes

- **Portainer:** *Stacks → Add stack*, paste `docker-compose.yml`, and add the variables from `.env.example` in the *Environment variables* section (at least `SONARA_DB_PASSWORD`).
- **Unraid:** use the Compose Manager plugin with the provided compose file (a native template is planned for Phase 10). Map `/mnt/user/media/music` to `SONARA_MUSIC_PATH` and `/mnt/user/appdata/sonara` to `SONARA_DATA_PATH`.
- **Synology:** Container Manager → *Project* → create from `docker-compose.yml`. Use folders under `/volume1/docker/sonara`.
- **TrueNAS SCALE:** deploy as a custom app via YAML (Compose) and point the paths at your datasets.

## 6. Updating

```bash
docker compose pull
docker compose up -d
```

Database migrations run automatically when the `api` container starts. Make a backup first (`docker compose exec api sonara backup`, or Settings → Backups); see [BACKUPS.md](BACKUPS.md) for restoring.

## 7. Building images locally (development / before the first release)

```bash
docker build -t ghcr.io/open-sonara/sonara-server:latest server
docker build -t ghcr.io/open-sonara/sonara-web:latest web
docker build -t ghcr.io/open-sonara/sonara-gateway:latest deploy/gateway
docker compose up -d
```
