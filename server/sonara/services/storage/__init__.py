"""Sonara Storage (Phase 31, spec §50): where media bytes live, behind one interface.

Developer guide
===============

Concepts
--------
* **Provider** (``storage_providers``): an account or endpoint plus credentials. ``kind`` is ``local`` (the server's
  filesystem, including SMB/NFS mounts), ``s3`` (any S3-compatible service; ``flavor`` picks quirks) or ``module``
  (a module's adapter). The built-in provider "This server" (local/disk) always exists.
* **Location** (``storage_locations``): a place inside a provider (bucket + prefix, or an absolute folder). A
  *library* location backs exactly one library root (``library_roots.storage_location_id``); *general* locations
  hold copies, backups, artwork. Locations start disabled; enabling needs a passing connection test (24 h).
* **Copies**: an ``AudioFile``'s primary copy is its root's location + ``relative_path``. Extra copies are
  ``media_asset_locations`` rows; the local cache is ``cache_entries``. Identity (``tracks.id``,
  ``audio_files.id``) never changes, whatever moves.

Getting an adapter
------------------
Never construct adapters yourself::

    from sonara.services.storage import registry
    adapter = registry.adapter_for(db, location)                    # background work
    adapter = registry.adapter_for(db, location, foreground=True)   # playback: no rate limits (circuit still applies)
    info = adapter.head("Artist/Album/01 Song.flac")                # keys are relative to the location

Check ``adapter.supports(Capability.X)`` before optional operations (``presign``, ``restore``, server-side copy…);
unsupported ones raise ``NotSupported``. ``registry.raw_adapter(db, location)`` skips instrumentation (connection
tests and health probes only). Capabilities: the flavor's declared set (``flavors.py``), changed by detected rows
(stored by connection tests) and overrides (``registry.capabilities_for``).

For whole-object work prefer :mod:`objects`: ``put_file`` (verified upload, quota, read-only check),
``get_to_file`` (atomic download), ``copy`` (verified; server-side when possible) and ``delete`` (audited; never a
primary unless ``allow_primary=True``).

The access layer (audio)
------------------------
:mod:`media` is how code reaches audio bytes; local roots behave exactly as before:

* ``media.copies(db, audio, purpose="read"|"stream"|"verify") -> list[Copy]`` best first;
* ``media.availability(db, audio)`` / ``media.availability_map(db, ids)`` (``{}`` on local-only servers);
* ``with media.local_file(db, audio, purpose="analysis") as path:`` a local path (staged download for remote files,
  removed afterwards; honours ``fetch_for_analysis``, the staging limit and the daily background budget);
* ``media.open_reader(db, audio)`` a seekable file object (a :class:`rangeio.RangeReader` for remote files, so
  mutagen reads tags with a few ranged requests);
* ``media.store_new(db, root, relative, source, move=...)`` places a new file in a local or remote root;
* ``media.write_sidecar(db, audio, ".lrc", data)``.

``media.MediaUnavailable`` maps to 503 ``media_unavailable`` (``details.reason``) or 409 ``media_archived``.
Scan and stream builders *add* functions to ``media``; they don't change these.

Adding an adapter kind
----------------------
Implement :class:`base.StorageAdapter` (``list``, ``head``, ``open``, ``write_file``, ``write_stream``, ``copy``,
``delete``; optionally ``read_range``, ``presign``, ``restore``, ``usage``, ``probe``, ``local_path``, and the
``_test_presign``/``_test_extras`` hooks of ``test()``), declare ``capabilities``, raise only :mod:`base` errors with
safe messages, then register a factory::

    def factory(ctx: registry.BuildContext) -> StorageAdapter:
        cred = ctx.credential()            # ResolvedCredential | None (env/file values read now)
        return MyAdapter(ctx.location, ctx.provider, cred, capabilities=ctx.capabilities, read_only=ctx.read_only)

    registry.register_kind("module", factory)
    flavors.register_flavor(Flavor("module", "<module_id>:<key>", ...))   # or flavors.add_module_loader(fn)

Every adapter is wrapped in ``InstrumentedAdapter`` automatically: no extra work for breaker, usage or limits.

Module storage adapters
-----------------------
:mod:`module_adapter` registers the ``module`` kind: Sonara modules declare adapters in their manifest's ``storage``
section (``storage:adapter`` permission, ``storage_integration`` capability; the SDKs serve the protocol) and each
becomes the flavor ``<module id>:<key>`` while the module is enabled and allowed. ``ModuleStorageAdapter`` calls the
module, signed (``modules/client.py``: ``storage_json``, ``storage_read`` for streamed ranged reads,
``storage_write`` for streamed uploads described by ``X-Sonara-Storage-Request``), adds the location's prefix to keys
and strips it from answers, and maps the module's error codes to :mod:`base` errors. Secret settings live in the
credential (kind ``module``), the others in ``provider.options.config`` (``prepare_provider``, ``check_options``,
``prepare_credential``). A module that is switched off, paused, unregistered or no longer allowed raises
``ModuleUnavailable`` (``open_circuit``: the location's circuit opens at the first failure);
``module_adapter.module_changed`` applies a module's new state when the module lifecycle changes it, and
``refuse_removal`` stops removing a module whose adapters are in use. Tests: ``tests/module_storage.py`` (a fake
module over real HTTP; fixtures ``storage_module`` and ``loopback``).

Usage, costs and background restrictions
----------------------------------------
:mod:`costs`: ``usage_report`` (``GET /storage/usage``: counters per day, stored bytes carried forward, estimated
costs from each location's ``pricing``, month to date and projected, the cache hit ratio; always ``estimated``),
``check_all`` (``storage.costs``, hourly: ``thresholds`` notify once per crossing and, with ``restrict_background``,
set ``background_restricted``), ``create_report`` / ``report_path`` (JSON and CSV under
``data_dir/exports/storage-reports``). **Background work must ask** ``costs.background_allowed(db, location)`` before
using a location: prefetch, replication, migration, integrity sampling and downloads for analysis pause on a
restricted location; playback never asks. ``media.local_file`` checks it for its background purposes.

Sonara Flow
-----------
:mod:`automation` is what the storage nodes (``flow/nodes/actions_storage.py``) call: ``free_bytes`` /
``lowest_free_bytes`` (quota room, and a local folder's disk), the jobs seam (``create_migration``,
``create_replication``, ``queue_integrity``, ``restore_track``: the jobs package by its contract names, or
``NotSupported`` while it's missing) and ``cache_unavailable``.

Instrumentation
---------------
``InstrumentedAdapter`` (``registry.py``) runs, for every call: the circuit breaker (``health.check``: fails fast
with ``ProviderUnavailable`` while open), then for background callers the per-location rate limit
(``requests_per_second``, Redis window) and concurrency limit (``max_concurrency``, Redis slots), then the call. It
counts class A/B requests and bytes (``usage.count``, flushed to ``storage_usage_records`` every 5 minutes) and
records the outcome (``health.record_success``/``record_failure``: only transient errors count; a transition emits
``storage.provider_unavailable``/``storage.provider_recovered`` exactly once and notifies administrators). It holds
no database session, so streaming threads can use it.

Errors
------
All in :mod:`base`, subclasses of ``StorageError`` (itself a ``SonaraError``, so the API maps them): ``ObjectNotFound``
(404), ``AccessDenied``, ``ProviderUnavailable`` (503, transient), ``ObjectArchived``, ``QuotaExceeded``,
``ReadOnlyLocation``, ``PreconditionFailed`` (412), ``ChecksumMismatch``, ``NotSupported`` (409 ``not_supported``),
``InvalidKey`` (422), ``EndpointNotAllowed`` (422). Each carries ``location_id`` and a message safe to show. Keys go
through ``base.validate_key`` (relative POSIX, no ``..``, no control characters, ≤ 1024 bytes with the prefix).

Never
-----
* delete a primary copy (or any source) unless a person explicitly configured it and the destination is verified;
* mark files missing, or delete rows, because a provider is unavailable or a listing failed;
* log, return, audit or export credentials (``credentials.out`` is the only response shape; audit details carry
  ids, names and kinds; use ``ResolvedCredential`` only in memory);
* trust an S3 ETag (or a composite multipart checksum) as a content checksum;
* set public ACLs, disable TLS verification (a private CA goes in ``provider.ca_certificate``), or contact an
  endpoint without ``endpoints.validate``;
* write to a read-only location or root.

Settings and tasks
------------------
Settings group ``storage`` (``config.settings(db)``, cached 15 s). Environment: ``SONARA_STORAGE_LOCAL_BASES``,
``SONARA_STORAGE_SECRET_PATHS``, ``SONARA_STORAGE_ALLOW_LOOPBACK`` (development/tests only). Periodic tasks:
``storage.health`` (every minute: due probes), ``storage.usage_flush`` (5 min), ``storage.usage_refresh`` and
``storage.multipart_cleanup`` (daily), ``storage.costs`` (hourly: thresholds and background restrictions);
``maintenance.notifications`` prunes health records after 30 days.

Stubs replaced by other builders: :mod:`cache` (cache builder) and :mod:`routing` (jobs builder) keep their
signatures.

Testing
-------
``tests/storage_helpers.py`` (fixtures registered in ``tests/conftest.py``):

* ``moto_s3`` (session): a ``moto.server.ThreadedMotoServer`` on 127.0.0.1; yields its endpoint URL. Loopback is
  allowed for tests (``SONARA_STORAGE_ALLOW_LOOPBACK=true`` in ``conftest.py``).
* ``moto_server`` (function): a private moto server the test may stop (``.endpoint``, ``.stop()``), to make a
  location unavailable mid-test.
* ``make_bucket(endpoint, name=None) -> str``, ``s3_client(endpoint)``;
* ``create_s3_provider(api, endpoint, ...) -> dict`` and ``create_s3_location(api, provider_id, bucket, ...) -> dict``
  through the API; ``s3_location(api, endpoint, ...) -> dict`` does bucket + provider + location + test + enable;
* ``create_local_location(api, path, ...) -> dict``;
* ``closed_endpoint() -> str``: an http address on 127.0.0.1 where nothing listens (point a provider at it with
  ``PATCH /storage/providers/{id}`` to make it unavailable).
"""
