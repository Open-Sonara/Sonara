"""Provider registry. Tests (and future providers) register replacements here."""

from __future__ import annotations

from sonara.providers.acquisition.base import AcquisitionProvider, InvalidSource, SourceRef

_providers: dict[str, AcquisitionProvider] = {}


def _defaults() -> dict[str, AcquisitionProvider]:
    if not _providers:
        from sonara.providers.acquisition.direct import (
            ArchiveProvider,
            FeedProvider,
            JamendoProvider,
            SoundCloudProvider,
        )
        from sonara.providers.acquisition.ytdlp import YtDlpProvider

        _providers["youtube"] = YtDlpProvider()
        for provider in (JamendoProvider(), ArchiveProvider(), SoundCloudProvider(), FeedProvider()):
            _providers[provider.id] = provider
    return _providers


def all_providers() -> list[AcquisitionProvider]:
    return list(_defaults().values())


def get(provider_id: str) -> AcquisitionProvider:
    providers = _defaults()
    if provider_id not in providers:
        raise InvalidSource(f"unknown provider {provider_id!r}")
    return providers[provider_id]


def register(provider: AcquisitionProvider) -> None:
    _defaults()
    _providers[provider.id] = provider


def reset() -> None:
    _providers.clear()


def parse(url: str) -> tuple[AcquisitionProvider, SourceRef]:
    """Find the provider that accepts ``url``."""
    errors = []
    for provider in _defaults().values():
        try:
            return provider, provider.parse(url)
        except InvalidSource as exc:
            errors.append(str(exc))
    raise InvalidSource(errors[0] if errors else "unsupported link")
