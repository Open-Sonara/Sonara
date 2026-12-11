<p align="center">
  <img src="web/public/icons/icon.svg" width="88" alt="">
</p>

<h1 align="center">Sonara</h1>

<p align="center">
  <strong>Your music. Your server. Your rules.</strong><br>
  A self-hosted music streaming and library platform: the feel of a modern streaming app, for the music you own.
</p>

<p align="center">
  <a href="LICENSE"><img alt="License: AGPL-3.0-or-later" src="https://img.shields.io/badge/license-AGPL--3.0--or--later-3b82f6"></a>
  <img alt="Version 1.0.0" src="https://img.shields.io/badge/version-1.0.0-ff7a45">
  <img alt="Docker images for amd64 and arm64" src="https://img.shields.io/badge/docker-amd64%20%7C%20arm64-2496ED?logo=docker&amp;logoColor=white">
  <img alt="Installable web app" src="https://img.shields.io/badge/PWA-offline%20listening-5a0fc8">
</p>

<p align="center">
  <a href="#quick-start">Quick start</a> ·
  <a href="#screenshots">Screenshots</a> ·
  <a href="#features">Features</a> ·
  <a href="https://github.com/Open-Sonara/Sonara-Docs">Documentation</a> ·
  <a href="#tech-stack">Tech stack</a>
</p>

<p align="center">
  <img src="docs/images/home.png" alt="Sonara's Home page with the Nocturne theme: a simple sidebar, a violet glow, quick-access tiles, mixes made for you, Now Playing on the right and a waveform seek bar" width="100%">
</p>

Scan and stream your own collection, bring your playlists over from other services and keep them in sync, let the library identify, enrich and sort itself, and share it with the people you live with. No subscriptions, no ads, no mandatory cloud services.

> **1.0.** Everything below is implemented and tested. See [ROADMAP.md](ROADMAP.md) and [docs/PROGRESS.md](docs/PROGRESS.md).

## Screenshots

<table>
  <tr>
    <td width="50%"><img src="docs/images/album.png" alt="An album page with the track list, quality badges and Now Playing in the side panel"><br><sub><b>Albums</b>: lossless badges, likes and Now Playing beside the list.</sub></td>
    <td width="50%"><img src="docs/images/lyrics.png" alt="The full-screen player with synchronized lyrics"><br><sub><b>Full-screen player</b> with synchronized lyrics from <code>.lrc</code> files or LRCLIB.</sub></td>
  </tr>
  <tr>
    <td><img src="docs/images/stats.png" alt="Listening statistics: listening time, streaks, most active hours and days"><br><sub><b>Listening statistics</b> and a yearly <b>Rewind</b>, private to each person.</sub></td>
    <td><img src="docs/images/light.png" alt="A playlist in the Paper theme, light mode"><br><sub><b>Themes</b>: Paper in light mode; every theme is checked for contrast.</sub></td>
  </tr>
  <tr>
    <td><img src="docs/images/customize.png" alt="Settings, Appearance, Customize: a choice for every part of the interface"><br><sub><b>Customize</b> every part: seek bar, player, cards, sidebar, fonts and more.</sub></td>
    <td><img src="docs/images/visualizer.png" alt="Now Playing with the Spectrum module's visualizer"><br><sub><b>Modules</b> add pages, panels and sandboxed components, like this visualizer.</sub></td>
  </tr>
</table>

<p align="center">
  <img src="docs/images/mobile-album.png" alt="An album on a phone" width="24%">
  &nbsp;
  <img src="docs/images/mobile-player.png" alt="The full-screen player on a phone" width="24%">
</p>

<p align="center"><sub>Screenshots use a generated demo library: fictional artists, synthesized music and generated cover art.</sub></p>

## Features

**Listen**
- A persistent player with gapless playback, crossfade, loudness normalization, an equalizer and on-demand transcoding.
- Synchronized lyrics, a queue you can reorder, a full-screen player and Sonara Connect to move playback between your devices.
- Works with Subsonic and OpenSubsonic apps (Symfonium, Amperfy, Feishin and others) through app passwords made just for them.
- Installable on phones and desktops, with downloads for offline listening.

**Organize**
- Scans MP3, FLAC, AAC/M4A, ALAC, Opus, Ogg Vorbis, WAV and more, including read-only libraries.
- Identifies untagged music (fingerprints, AcoustID, optional paid services), enriches it from MusicBrainz and the Cover Art Archive, and sorts genres, moods, eras and languages with confidence scores.
- The Sonara Inbox sorts new files into your folder structure; duplicates and alternative versions are found and grouped.

**Bring your music in**
- Imports playlists from Spotify (metadata only), TIDAL, Deezer, Apple Music, YouTube, CSV/JSON, M3U and plain text, with a version-aware matching engine (live, remixes, sped-up, clean or explicit…).
- Keeps imported playlists and feeds in sync, and acquires tracks only from sources an administrator authorizes.

**Discover and share**
- Smart playlists, daily mixes and radio, computed on your server.
- Multiple people with roles, invitations and content restrictions; shared and collaborative playlists; listening statistics and Rewind.
- A public Now Playing API and widgets, notifications to Discord or webhooks, two-step sign-in and single sign-on.

**Make it yours**
- Themes as data: colors, fonts, backgrounds and a choice for every part of the interface, always checked for contrast.
- Modules add music services, recognition, pages, panels, slots and sandboxed components; templates share layouts and smart playlists. All of it comes from the signed [Sonara registry](https://github.com/Open-Sonara/Sonara-Registry).

**Run it anywhere**
- One `docker compose up`, one exposed port, AMD64 and ARM64 images, ready-made files for Unraid, Synology, TrueNAS, Portainer and Raspberry Pi.
- A demo mode for public showcases, with temporary guest accounts.

## Quick start

```bash
curl -fsSLO https://raw.githubusercontent.com/Open-Sonara/Sonara/main/docker-compose.yml
curl -fsSL  https://raw.githubusercontent.com/Open-Sonara/Sonara/main/.env.example -o .env
# set SONARA_DB_PASSWORD and SONARA_MUSIC_PATH in .env
docker compose up -d
```

Then open `http://<server>:8080` and follow the setup wizard. Full instructions, NAS platforms and reverse proxies: [INSTALLATION.md](https://github.com/Open-Sonara/Sonara-Docs/blob/main/INSTALLATION.md).

## Documentation

### Guides

The guides live in [Sonara-Docs](https://github.com/Open-Sonara/Sonara-Docs).

| Guide | What's in it |
|-------|--------------|
| [Installation](https://github.com/Open-Sonara/Sonara-Docs/blob/main/INSTALLATION.md) | Docker, NAS platforms, reverse proxies, updates |
| [Configuration](https://github.com/Open-Sonara/Sonara-Docs/blob/main/CONFIGURATION.md) | Environment variables and server settings |
| [Backups](https://github.com/Open-Sonara/Sonara-Docs/blob/main/BACKUPS.md) · [Troubleshooting](https://github.com/Open-Sonara/Sonara-Docs/blob/main/TROUBLESHOOTING.md) | Keeping your server safe and healthy |
| [Demo mode](https://github.com/Open-Sonara/Sonara-Docs/blob/main/DEMO.md) | Running a public demo |
| [Developers](https://github.com/Open-Sonara/Sonara-Docs/blob/main/DEVELOPERS.md) | API keys, real-time events, Now Playing widgets |
| [Modules](https://github.com/Open-Sonara/Sonara-Docs/blob/main/MODULES.md) · [Themes](https://github.com/Open-Sonara/Sonara-Docs/blob/main/THEMES.md) · [SDKs](https://github.com/Open-Sonara/Sonara-Docs/blob/main/SDK.md) | Extending Sonara |

### In this repository

| Document | What's in it |
|----------|--------------|
| [docs/API.md](docs/API.md) | Every REST endpoint. Your server also serves the OpenAPI reference at `/api/docs`. |
| [docs/DATABASE.md](docs/DATABASE.md) | The database schema, table by table, with the migration that added each part |
| [ARCHITECTURE.md](ARCHITECTURE.md) | How the services fit together, and the decisions behind them |
| [SECURITY.md](SECURITY.md) | The threat model, and how to report a vulnerability |
| [CONTRIBUTING.md](CONTRIBUTING.md) | Setting up a development environment, checks and coding standards |
| [ROADMAP.md](ROADMAP.md) · [CHANGELOG.md](CHANGELOG.md) | Where Sonara is going, and what changed |

### The Sonara project

<table>
  <tr>
    <td width="33%" valign="top">
      <a href="https://github.com/Open-Sonara/Sonara-Docs"><b>Sonara-Docs</b></a><br>
      <sub>Guides for running and extending Sonara</sub>
    </td>
    <td width="33%" valign="top">
      <a href="https://github.com/Open-Sonara/Sonara-Registry"><b>Sonara-Registry</b></a><br>
      <sub>The signed index of modules, themes and templates, official and community</sub>
    </td>
    <td width="33%" valign="top">
      <a href="https://github.com/Open-Sonara/Sonara-SDK"><b>Sonara-SDK</b></a><br>
      <sub>Python and TypeScript SDKs for building modules</sub>
    </td>
  </tr>
  <tr>
    <td valign="top">
      <a href="https://github.com/Open-Sonara/Sonara-Modules"><b>Sonara-Modules</b></a><br>
      <sub>Official modules: Shazam recognition, the Spectrum visualizer, Listening Journal</sub>
    </td>
    <td valign="top">
      <a href="https://github.com/Open-Sonara/Sonara-Themes"><b>Sonara-Themes</b></a><br>
      <sub>Official themes: Midnight, Paper, Nocturne and Ultraviolet</sub>
    </td>
    <td valign="top">
      <a href="https://github.com/Open-Sonara/Sonara-NAS"><b>Sonara-NAS</b></a><br>
      <sub>Ready-made files for Unraid, Synology, TrueNAS, Portainer and Raspberry Pi</sub>
    </td>
  </tr>
  <tr>
    <td valign="top">
      <a href="https://github.com/Open-Sonara/Sonara-Desktop"><b>Sonara-Desktop</b></a><br>
      <sub>The desktop app: Windows first, macOS and Linux to follow</sub>
    </td>
    <td valign="top"></td>
    <td valign="top"></td>
  </tr>
</table>

## Tech stack

| Layer | Built with | What it does |
|-------|------------|--------------|
| **Web app** | <img alt="Next.js 16" src="https://img.shields.io/badge/Next.js-16-000000?logo=nextdotjs&amp;logoColor=white"> <img alt="React 19" src="https://img.shields.io/badge/React-19-149eca?logo=react&amp;logoColor=white"> <img alt="TypeScript" src="https://img.shields.io/badge/TypeScript-5-3178c6?logo=typescript&amp;logoColor=white"> <img alt="Tailwind CSS 4" src="https://img.shields.io/badge/Tailwind_CSS-4-06b6d4?logo=tailwindcss&amp;logoColor=white"> | The interface and the installable app. TanStack Query for server state, Zustand for the player, Radix UI for accessible controls. |
| **API and workers** | <img alt="Python 3.12" src="https://img.shields.io/badge/Python-3.12-3776ab?logo=python&amp;logoColor=white"> <img alt="FastAPI" src="https://img.shields.io/badge/FastAPI-009688?logo=fastapi&amp;logoColor=white"> <img alt="SQLAlchemy 2" src="https://img.shields.io/badge/SQLAlchemy-2-d71f00?logo=sqlalchemy&amp;logoColor=white"> <img alt="Celery 5" src="https://img.shields.io/badge/Celery-5-37814a?logo=celery&amp;logoColor=white"> | The REST API, Pydantic validation and Alembic migrations; background workers and a durable scheduler for scans, imports and analysis. |
| **Data** | <img alt="PostgreSQL 17" src="https://img.shields.io/badge/PostgreSQL-17-4169e1?logo=postgresql&amp;logoColor=white"> <img alt="Valkey 8" src="https://img.shields.io/badge/Valkey-8-6983ff"> | PostgreSQL is the source of truth, with trigram search; Valkey carries queues, caches and live events. |
| **Audio** | <img alt="FFmpeg" src="https://img.shields.io/badge/FFmpeg-007808?logo=ffmpeg&amp;logoColor=white"> <img alt="Mutagen" src="https://img.shields.io/badge/Mutagen-tags-555555"> <img alt="Chromaprint" src="https://img.shields.io/badge/Chromaprint-fingerprints-555555"> <img alt="yt-dlp" src="https://img.shields.io/badge/yt--dlp-authorized_sources-555555"> | Tags and artwork, transcoding, waveforms, loudness and tempo, recognition by fingerprint. |
| **Delivery** | <img alt="Docker" src="https://img.shields.io/badge/Docker-Compose-2496ed?logo=docker&amp;logoColor=white"> <img alt="Caddy 2" src="https://img.shields.io/badge/Caddy-2-1f88c0?logo=caddy&amp;logoColor=white"> | Multi-architecture images and one gateway in front of everything, with strict security headers. |
| **Extending** | <img alt="Python SDK" src="https://img.shields.io/badge/SDK-Python-3776ab?logo=python&amp;logoColor=white"> <img alt="TypeScript SDK" src="https://img.shields.io/badge/SDK-TypeScript-3178c6?logo=typescript&amp;logoColor=white"> | Modules talk to Sonara through a signed, versioned protocol; themes and templates are plain, checked data. |

## Legal

Sonara manages music you have the right to use. It does not download or decrypt audio from Spotify or other DRM-protected services, does not circumvent access controls, and only acquires media from sources an administrator explicitly authorizes.

## License

Copyright © 2026 Zoey Hart.

Sonara is free software: you can redistribute it and/or modify it under the terms of the **GNU Affero General Public License v3.0 or later**. See [LICENSE](LICENSE).
