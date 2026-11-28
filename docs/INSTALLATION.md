# Installing Sonara

Sonara runs as a set of Docker containers. You need Docker Engine 24+ with the Compose plugin (or Docker Desktop, Portainer, Unraid, TrueNAS SCALE, Synology Container Manager).

> **Status:** Sonara is preparing its first release. Images are published to GitHub Container Registry (`ghcr.io/open-sonara/sonara-server`, `-web`, `-gateway`) for `linux/amd64` and `linux/arm64` when the release workflow runs. Until the first tagged release you can build them locally (see the end of this page).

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
2. **Music library** — pick folders inside `/data/music` (your `SONARA_MUSIC_PATH`). Mark existing collections read-only; create an empty *managed* library for music Sonara acquires.
3. **Audio preferences** — formats, streaming quality, transcoding, organization template.
4. **Integrations** — optional providers and their availability.
5. **Background processing** — scan schedule, sync frequency, concurrency.
6. **Done** — review storage, services and integration status.

Check status at any time with `docker compose ps` (all services should become `healthy`).

## 2. Storage

Everything lives under `/data` inside the containers:

| Container path | Host path (`.env`) | Contents |
|----------------|--------------------|----------|
| `/data/music` | `SONARA_MUSIC_PATH` | Your music. Add `:ro` to the mount in `docker-compose.yml` for read-only. |
| `/data` | `SONARA_DATA_PATH` | Sonara's own folders below. **Back this up.** |
| `/data/config` | (inside the data path) | Configuration and the secret key. |
| `/data/artwork`, `/data/cache` | (inside the data path) | Artwork and thumbnails; the transcode cache. |
| `/data/backups` | (inside the data path) | Sonara's backups ([BACKUPS.md](BACKUPS.md)). |
| `/data/downloads` | (inside the data path) | Acquisitions in progress (temporary files). |
| `/data/inbox` | (inside the data path, or its own mount) | Music to sort into the library (Sonara Inbox). |
| `/data/quarantine` | (inside the data path) | Files that need review before they enter the library. |

Any of them can live elsewhere: add a volume for that container path in `docker-compose.yml` (for example `- /mnt/fast/sonara-cache:/data/cache`). Sonara only changes ownership of its own folders (`config`, `artwork`, `cache`, `backups`, `downloads`, `quarantine`), never of `/data/music` or `/data/inbox`.
| named volume `postgres-data` | — | Database. Sonara backs it up itself (daily, into `/data/backups`); see [BACKUPS.md](BACKUPS.md). |

Multiple music locations: mount each under `/data/music` (e.g. `/mnt/disk1/music:/data/music/disk1` and `/mnt/disk2/flac:/data/music/flac:ro`) and add each folder in the wizard. To use other locations, set `SONARA_LIBRARY_BASES` (comma-separated container paths).

**Coming from an earlier development build** that mounted music at `/music`: change the volume to `/data/music` (and drop the old `/downloads` volume; downloads now live in `/data/downloads`), start Sonara, then point the library folders at the new path:

```bash
docker compose run --rm api library relocate --from /music --to /data/music --dry-run   # check
docker compose run --rm api library relocate --from /music --to /data/music
```

Files keep their relative paths, so nothing is rescanned from scratch. Alternatively keep the old mount and set `SONARA_LIBRARY_BASES=/music`.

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

## 5. Platforms

Sonara is several containers (gateway, web, api, worker, scheduler, PostgreSQL, Valkey), so every platform runs it from the Compose file. The images are multi-architecture (`linux/amd64` and `linux/arm64`), so ARM boards and ARM NAS models work the same way.

### Portainer

1. *Stacks → Add stack*, name it `sonara`.
2. Build method *Repository* (`https://github.com/Open-Sonara/Sonara`, compose path `docker-compose.yml`), or *Web editor* with the contents of `docker-compose.yml`.
3. Under *Environment variables*, add at least `SONARA_DB_PASSWORD`, `SONARA_MUSIC_PATH` and `SONARA_DATA_PATH` (absolute host paths), plus anything else from `.env.example` you need.
4. *Deploy the stack*. Updating: *Pull and redeploy*.

### Unraid

There's no single-container Community Applications template, because Sonara needs several cooperating containers. Use the **Compose Manager** plugin (Community Applications → *Docker Compose Manager*):

1. *Docker* tab → *Compose* → *Add new stack* `sonara`, then *Edit stack* → *Compose file* and paste `docker-compose.yml`.
2. *Env file*:
   ```
   SONARA_DB_PASSWORD=<a long random password>
   SONARA_MUSIC_PATH=/mnt/user/media/music
   SONARA_DATA_PATH=/mnt/user/appdata/sonara/data
   PUID=99
   PGID=100
   SONARA_PORT=8080
   ```
3. *Compose up*. The WebUI is `http://<unraid-ip>:8080`.
4. For read-only access to your collection, change the music volume in the compose file to `${SONARA_MUSIC_PATH}:/data/music:ro`, and add a separate writable share for a managed library (for example `/mnt/user/media/sonara:/data/music/managed`).

Keep `appdata` on the cache pool. The database lives in the `postgres-data` volume inside Docker's image (`docker.img` or the Docker directory); include it in your backups, or use Sonara's own backups (see [BACKUPS.md](BACKUPS.md)), which land in `/mnt/user/appdata/sonara/data/backups`.

### Synology DSM 7.2+ (Container Manager)

1. Create `/volume1/docker/sonara/data` in File Station, and note your music share, for example `/volume1/music`.
2. Find your user's IDs over SSH with `id <user>`, or use the defaults below and give that user read access to the music share.
3. *Container Manager → Project → Create*: path `/volume1/docker/sonara`, *Create docker-compose.yml*, and paste the file. Then add a `.env` next to it (File Station or SSH) with:
   ```
   SONARA_DB_PASSWORD=<a long random password>
   SONARA_MUSIC_PATH=/volume1/music
   SONARA_DATA_PATH=/volume1/docker/sonara/data
   PUID=1026
   PGID=100
   ```
4. Build and start the project. Use *Control Panel → Login Portal → Advanced → Reverse Proxy* to put HTTPS in front (enable the WebSocket headers under *Custom Header → Create → WebSocket*).

ARM-based models (for example the *j* and *play* series) use the arm64 images automatically, though low-memory models (1–2 GB) will be slow at audio analysis. Turn analysis off in Settings → Library if needed.

### TrueNAS SCALE 24.10+ (Electric Eel)

1. Create a dataset, for example `tank/apps/sonara/data`. Give the `apps` user (568) write access, and read access to your music dataset.
2. *Apps → Discover Apps → ⋮ → Install via YAML*, name it `sonara`, and paste `docker-compose.yml` with the variables written out. TrueNAS doesn't read a `.env` file, so replace each `${VAR:-default}` with your value:
   - `SONARA_DB_PASSWORD` in both the `x-server` and `postgres` sections
   - volumes such as `/mnt/tank/apps/sonara/data:/data` and `/mnt/tank/media/music:/data/music:ro`
   - `PUID: "568"` and `PGID: "568"`
3. Save. The app shows in *Installed*; open `http://<truenas-ip>:8080`.

On older TrueNAS SCALE releases (Dragonfish and earlier), use the Dockge or Portainer catalog app and follow the Portainer steps.

### Raspberry Pi and other ARM boards

Use a 64-bit OS (Raspberry Pi OS 64-bit, Ubuntu Server arm64). A Pi 4 or 5 with 4 GB or more runs Sonara comfortably for personal libraries. Store the database and `/data` on an SSD rather than the SD card. Transcoding and audio analysis are CPU-bound, so lower `SONARA_WORKER_CONCURRENCY` to 2 on a Pi.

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
