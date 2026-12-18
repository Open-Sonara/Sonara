"""Deployment configuration read from the environment (``SONARA_*``).

Operator preferences that are edited in the UI live in the ``system_settings`` table instead
(see :mod:`sonara.services.settings`).
"""

from __future__ import annotations

import ipaddress
from functools import lru_cache
from pathlib import Path
from typing import Annotated, Literal

from pydantic import Field, SecretStr, field_validator
from pydantic_settings import BaseSettings, NoDecode, SettingsConfigDict

_PRIVATE_NETWORKS = "127.0.0.0/8,::1/128,10.0.0.0/8,172.16.0.0/12,192.168.0.0/16,fc00::/7"


def _split_csv(value: object) -> object:
    if isinstance(value, str):
        return [item.strip() for item in value.split(",") if item.strip()]
    return value


class Settings(BaseSettings):
    # An empty variable counts as unset: docker-compose.yml passes optional settings left blank in .env as
    # empty strings (an empty SONARA_SECRET_KEY must mean "generate one", not a too-short key).
    model_config = SettingsConfigDict(
        env_prefix="SONARA_", env_file=".env", extra="ignore", env_ignore_empty=True
    )

    # --- Runtime -------------------------------------------------------------------------
    environment: Literal["production", "development", "test"] = "production"
    log_level: Literal["DEBUG", "INFO", "WARNING", "ERROR"] = "INFO"
    log_format: Literal["json", "console"] = "json"

    # --- Services ------------------------------------------------------------------------
    # Either a full URL, or the individual parts below (safer for passwords with special characters).
    database_url: str | None = None
    db_host: str = "postgres"
    db_port: int = 5432
    db_user: str = "sonara"
    db_password: SecretStr | None = None
    db_name: str = "sonara"
    database_pool_size: int = Field(default=10, ge=1, le=100)
    redis_url: str = "redis://redis:6379/0"
    auto_migrate: bool = True
    # Sonara Vault: before applying pending migrations, write a database + configuration recovery point to the
    # built-in backup folder (a failure refuses the start). Off: migrate without it (logged loudly).
    vault_preupgrade_backup: bool = True

    # --- HTTP ----------------------------------------------------------------------------
    api_host: str = "0.0.0.0"  # noqa: S104 - container-internal bind
    api_port: int = 8000
    public_url: str | None = None
    # Contact shown to MusicBrainz in the User-Agent (a URL or e-mail); defaults to the project page.
    musicbrainz_contact: str | None = Field(default=None, max_length=200)
    # Your own Last.fm API key (https://www.last.fm/api/account/create); enables Last.fm tags.
    lastfm_api_key: str | None = Field(default=None, max_length=64)
    # The same API account's shared secret: people can then connect their Last.fm accounts for scrobbling.
    lastfm_api_secret: SecretStr | None = None
    # Your own AcoustID application key (https://acoustid.org/new-application) for recognizing unknown music.
    acoustid_api_key: str | None = Field(default=None, max_length=64)
    # Your own Jamendo client ID (https://developer.jamendo.com, free for non-commercial use) for the Jamendo
    # integration: Creative Commons music, with downloads where artists allow them.
    jamendo_client_id: str | None = Field(default=None, max_length=64)
    # Your own TIDAL app (https://developer.tidal.com) for TIDAL's catalog: search, albums, artists and public
    # playlists (metadata only), and the catalog country.
    tidal_client_id: str | None = Field(default=None, max_length=100)
    tidal_client_secret: SecretStr | None = None
    tidal_country: str | None = Field(default=None, max_length=2)  # empty: US
    # Your own SoundCloud app (https://developers.soundcloud.com; needs SoundCloud Artist Pro): search, playlists,
    # artists' tracks and downloads where artists allow them. Without it only single track links are described.
    soundcloud_client_id: str | None = Field(default=None, max_length=100)
    soundcloud_client_secret: SecretStr | None = None
    # Optional paid recognition services (your own accounts). They receive a short audio clip, only when the free
    # providers weren't conclusive, within the daily limit in the recognition settings; they also power
    # microphone recognition. AudD: https://dashboard.audd.io; ACRCloud: an "Audio & Video Recognition" project.
    audd_api_token: SecretStr | None = None
    acrcloud_host: str | None = Field(default=None, max_length=120)  # e.g. identify-eu-west-1.acrcloud.com
    acrcloud_access_key: str | None = Field(default=None, max_length=100)
    acrcloud_access_secret: SecretStr | None = None
    # Module directories: the official one and the community one. Each is the address of a registry.json (empty:
    # not used) and the Ed25519 public key its index must be signed with (base64 of the 32 raw bytes, or PEM).
    # Nothing is ever installed automatically; administrators choose releases in Administration > Modules.
    # The Sonara registry (registry_version 2): one directory of modules, themes and templates, and the key its
    # index is signed with. Entries signed with the official key (and their releases) count as official.
    registry_url: str | None = Field(default=None, max_length=500)
    registry_public_key: str | None = Field(default=None, max_length=500)
    official_public_key: str | None = Field(default=None, max_length=500)
    official_modules_url: str | None = Field(default=None, max_length=500)
    official_modules_public_key: str | None = Field(default=None, max_length=500)
    community_modules_url: str | None = Field(default=None, max_length=500)
    community_modules_public_key: str | None = Field(default=None, max_length=500)
    # Client secret for single sign-on (OpenID Connect), if the provider requires one.
    oidc_client_secret: SecretStr | None = None
    cookie_secure: Literal["auto", "true", "false"] = "auto"
    trusted_proxies: Annotated[list[str], NoDecode] = Field(
        default_factory=lambda: _split_csv(_PRIVATE_NETWORKS)  # type: ignore[arg-type]
    )
    cors_origins: Annotated[list[str], NoDecode] = Field(default_factory=list)
    # Demo mode: visitors press "Try the demo" and get a temporary guest account that is deleted, with everything
    # it created, after demo_guest_hours. Guests can't bring content in, take audio files out, change what other
    # people see, make Sonara contact addresses or make anything public. Public registration closes.
    demo_mode: bool = False
    demo_guest_hours: int = Field(default=3, ge=1, le=72)
    demo_max_guests: int = Field(default=100, ge=1, le=10_000)
    demo_guests_per_ip: int = Field(default=5, ge=1, le=1000)  # new guests per address per hour
    # A playlist Sonara subscribes to for the demo (YouTube, Jamendo, the Internet Archive, SoundCloud or a feed):
    # its tracks are downloaded into the library and the playlist is shown to every guest. Use music you may share.
    demo_playlist: str | None = Field(default=None, max_length=2000)
    demo_playlist_max_tracks: int = Field(default=50, ge=1, le=500)

    # --- Security ------------------------------------------------------------------------
    secret_key: SecretStr | None = None
    setup_token: SecretStr | None = None
    session_idle_days: int = Field(default=30, ge=1, le=365)
    session_absolute_days: int = Field(default=90, ge=1, le=730)
    login_rate_limit_per_ip: int = Field(default=20, ge=1)
    login_rate_limit_per_user: int = Field(default=10, ge=1)
    login_rate_limit_window_s: int = Field(default=900, ge=60)

    # --- Storage -------------------------------------------------------------------------
    data_dir: Path = Path("/data")
    config_dir: Path | None = None
    artwork_dir: Path | None = None
    cache_dir: Path | None = None
    backup_dir: Path | None = None
    # Everything lives under /data by default: data/music (your library), data/downloads, data/inbox,
    # data/quarantine, data/videos, and Sonara's own config, artwork, cache and backups.
    downloads_dir: Path | None = None
    inbox_dir: Path | None = None
    quarantine_dir: Path | None = None
    videos_dir: Path | None = None
    # The VA-API render device used when the video settings choose VA-API hardware transcoding.
    video_vaapi_device: str = Field(default="/dev/dri/renderD128", max_length=200)
    library_bases: Annotated[list[Path], NoDecode] = Field(default_factory=lambda: [Path("/data/music")])
    # Sonara Storage (Phase 31). Extra folders local storage locations may use besides the library bases and the
    # data folder, e.g. SMB/CIFS or NFS shares mounted into the container (comma-separated absolute paths).
    storage_local_bases: Annotated[list[Path], NoDecode] = Field(default_factory=list)
    # Folders file-based storage credentials may be read from besides /run/secrets and the config folder.
    storage_secret_paths: Annotated[list[Path], NoDecode] = Field(default_factory=list)
    # Development and test setting only: let storage endpoints point at this machine (127.0.0.1), e.g. a local
    # MinIO or the test suite's S3 server. Never enable it on a server other people use.
    storage_allow_loopback: bool = False

    # --- Background processing -----------------------------------------------------------
    max_download_concurrency: int = Field(default=4, ge=1, le=32)
    worker_concurrency: int = Field(default=4, ge=1, le=64)
    # FFmpeg transcodes running at once in the API (more requests stream the original or wait briefly).
    max_transcodes: int = Field(default=2, ge=1, le=32)

    @field_validator("trusted_proxies", "cors_origins", mode="before")
    @classmethod
    def _csv(cls, value: object) -> object:
        return _split_csv(value)

    @field_validator("library_bases", "storage_local_bases", "storage_secret_paths", mode="before")
    @classmethod
    def _bases(cls, value: object) -> object:
        return _split_csv(value)

    @field_validator("trusted_proxies")
    @classmethod
    def _validate_networks(cls, value: list[str]) -> list[str]:
        for item in value:
            ipaddress.ip_network(item, strict=False)
        return value

    @field_validator("library_bases", "storage_local_bases", "storage_secret_paths")
    @classmethod
    def _absolute_bases(cls, value: list[Path]) -> list[Path]:
        for base in value:
            # A rooted POSIX path is accepted on Windows too, so defaults load on developer machines.
            if not (base.is_absolute() or base.as_posix().startswith("/")):
                raise ValueError(f"must be an absolute path: {base}")
        return value

    @property
    def resolved_database_url(self) -> str:
        if self.database_url:
            return self.database_url
        from sqlalchemy.engine import URL

        return URL.create(
            "postgresql+psycopg",
            username=self.db_user,
            password=self.db_password.get_secret_value() if self.db_password else None,
            host=self.db_host,
            port=self.db_port,
            database=self.db_name,
        ).render_as_string(hide_password=False)

    # Derived directories --------------------------------------------------------------------
    @property
    def resolved_config_dir(self) -> Path:
        return self.config_dir or self.data_dir / "config"

    @property
    def resolved_artwork_dir(self) -> Path:
        return self.artwork_dir or self.data_dir / "artwork"

    @property
    def resolved_cache_dir(self) -> Path:
        return self.cache_dir or self.data_dir / "cache"

    @property
    def resolved_backup_dir(self) -> Path:
        return self.backup_dir or self.data_dir / "backups"

    @property
    def resolved_downloads_dir(self) -> Path:
        return self.downloads_dir or self.data_dir / "downloads"

    @property
    def resolved_inbox_dir(self) -> Path:
        return self.inbox_dir or self.data_dir / "inbox"

    @property
    def resolved_quarantine_dir(self) -> Path:
        return self.quarantine_dir or self.data_dir / "quarantine"

    @property
    def resolved_videos_dir(self) -> Path:
        return self.videos_dir or self.data_dir / "videos"

    @property
    def trusted_networks(self) -> list[ipaddress.IPv4Network | ipaddress.IPv6Network]:
        return [ipaddress.ip_network(item, strict=False) for item in self.trusted_proxies]

    @property
    def is_production(self) -> bool:
        return self.environment == "production"


@lru_cache
def get_settings() -> Settings:
    return Settings()
