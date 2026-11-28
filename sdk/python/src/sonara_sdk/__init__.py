"""Sonara SDK for Python.

* :class:`SonaraClient` — the REST API with an API key (or a module's service key), with typed errors.
* :func:`events` — server-sent events (``/api/v1/events``) as an iterator, resuming with ``since``.
* :class:`Module` — everything a module service needs: request signature checks, hooks, health, UI pages, actions,
  provider and recognition operations, and a dependency-free HTTP server.
* :mod:`sonara_sdk.ui` — the declarative interface blocks.
* :mod:`sonara_sdk.manifest` — building and checking manifests.
* :mod:`sonara_sdk.testing` — a mock Sonara server and helpers to call a module as Sonara would.
* :mod:`sonara_sdk.log` — JSON logging for module containers.
* :mod:`sonara_sdk.registry` — checksums, signing keys and index entries for module directories
  (``python -m sonara_sdk.registry --help``; signing needs ``pip install sonara-sdk[registry]``).
"""

from sonara_sdk.client import SonaraAPIError, SonaraClient, events
from sonara_sdk.manifest import Manifest
from sonara_sdk.module import HookEvent, Module, NotFound, sign, verify

__all__ = ["HookEvent", "Manifest", "Module", "NotFound", "SonaraAPIError", "SonaraClient", "events", "sign", "verify"]
__version__ = "1.0.0"
API_VERSION = "1"
