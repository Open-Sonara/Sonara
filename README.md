# Sonara

**Your music. Your server. Your rules.**

Sonara is an open-source, self-hosted music streaming and library management platform. It aims to combine a modern streaming-app experience with self-hosted library management: scan and stream your own collection, migrate playlists from other services, keep imported playlists in sync, acquire tracks from sources you have authorized, and let the library organize, enrich and categorize itself.

No subscriptions, no ads, no mandatory cloud services.

> **Project status: 1.0.** Phases 1–10 are implemented and tested: library scanning and streaming, playlists, imports and synchronization, categorization, discovery, the advanced player, multi-user features with statistics, and release preparation (benchmarks, security and accessibility reviews, installable web app with offline listening, backups). The 1.x series adds recognition of unidentified music, the Sonara Inbox, Rewind, a public Now Playing API, more music services and music videos. See [ROADMAP.md](ROADMAP.md) and [docs/PROGRESS.md](docs/PROGRESS.md).

## Highlights

- Spotify-style interface with a persistent player, dark and light themes and artwork-driven colors.
- Library scanning for MP3, FLAC, AAC/M4A, ALAC, Opus, Ogg Vorbis, WAV and more, with read-only library support.
- Playlist migration from Spotify (metadata only), CSV/JSON, M3U and plain text, with a version-aware matching engine (live vs. studio, remixes, sped-up, clean/explicit…).
- YouTube playlist import and continuous synchronization, with acquisition only from sources the administrator authorizes.
- Metadata enrichment (MusicBrainz, Cover Art Archive), automatic genre/mood/era/language categorization with confidence scores, and an editor with locks and undo.
- Smart playlists, personalized mixes, artist/track radio — computed locally.
- Gapless playback, crossfade, loudness normalization, an equalizer, on-demand transcoding, and Sonara Connect to move and control playback across your devices.
- Lyrics: embedded, `.lrc`, and LRCLIB downloads stored for offline use.
- Multi-user with roles, invitations, content restrictions, shared and collaborative playlists, listening statistics and "Wrapped" summaries.
- A notification center that can also post to Discord or any webhook; optional two-factor sign-in and single sign-on (OpenID Connect).
- One `docker compose up`, a single exposed port, AMD64 and ARM64 images.

## Quick start

```bash
curl -fsSLO https://raw.githubusercontent.com/Open-Sonara/Sonara/main/docker-compose.yml
curl -fsSL  https://raw.githubusercontent.com/Open-Sonara/Sonara/main/.env.example -o .env
# set SONARA_DB_PASSWORD and SONARA_MUSIC_PATH in .env
docker compose up -d
```

Then open `http://<server>:8080`. Full instructions: [INSTALLATION.md](https://github.com/Open-Sonara/Sonara-Docs/blob/main/INSTALLATION.md).

## Documentation

The guides live in [Open-Sonara/Sonara-Docs](https://github.com/Open-Sonara/Sonara-Docs):
- [INSTALLATION.md](https://github.com/Open-Sonara/Sonara-Docs/blob/main/INSTALLATION.md): Docker, NAS platforms, reverse proxies, updates.
- [CONFIGURATION.md](https://github.com/Open-Sonara/Sonara-Docs/blob/main/CONFIGURATION.md): environment variables and server settings.
- [BACKUPS.md](https://github.com/Open-Sonara/Sonara-Docs/blob/main/BACKUPS.md) and [TROUBLESHOOTING.md](https://github.com/Open-Sonara/Sonara-Docs/blob/main/TROUBLESHOOTING.md).
- [DEVELOPERS.md](https://github.com/Open-Sonara/Sonara-Docs/blob/main/DEVELOPERS.md): API keys, events, Now Playing widgets.
- [MODULES.md](https://github.com/Open-Sonara/Sonara-Docs/blob/main/MODULES.md): writing modules, and the Sonara registry.
- [THEMES.md](https://github.com/Open-Sonara/Sonara-Docs/blob/main/THEMES.md): the theme format and its contrast rules.
- [SDK.md](https://github.com/Open-Sonara/Sonara-Docs/blob/main/SDK.md): the Python and TypeScript SDKs.

**Related repositories:**
- [Sonara-Registry](https://github.com/Open-Sonara/Sonara-Registry): the registry of modules, themes and templates (official and community).
- [Sonara-Modules](https://github.com/Open-Sonara/Sonara-Modules): official modules.
- [Sonara-Themes](https://github.com/Open-Sonara/Sonara-Themes): official themes.
- [Sonara-NAS](https://github.com/Open-Sonara/Sonara-NAS): deployment files for NAS systems and small servers.
- [Sonara-SDK](https://github.com/Open-Sonara/Sonara-SDK): the SDKs.

References and project documents in this repository:

| Document | Contents |
|----------|----------|
| [docs/API.md](docs/API.md) | REST API (OpenAPI served at `/api/docs`) |
| [ARCHITECTURE.md](ARCHITECTURE.md) | System design and decisions |
| [docs/DATABASE.md](docs/DATABASE.md) | Database schema |
| [ROADMAP.md](ROADMAP.md) | Phased plan |
| [SECURITY.md](SECURITY.md) | Threat model and vulnerability reporting |
| [CONTRIBUTING.md](CONTRIBUTING.md) | Development setup and coding standards |

## Tech stack

Next.js · React · TypeScript · Tailwind CSS · TanStack Query · Zustand — FastAPI · SQLAlchemy · Alembic · PostgreSQL · Valkey/Redis · Celery — FFmpeg · Mutagen · Chromaprint · yt-dlp — Docker · Caddy · GitHub Actions.

## Legal

Sonara manages music you have the right to use. It does not download or decrypt audio from Spotify or other DRM-protected services, does not circumvent access controls, and only acquires media from sources an administrator explicitly authorizes.

## License

Copyright © 2026 Zoey Hart.

Sonara is free software: you can redistribute it and/or modify it under the terms of the **GNU Affero General Public License v3.0 or later**. See [LICENSE](LICENSE).
