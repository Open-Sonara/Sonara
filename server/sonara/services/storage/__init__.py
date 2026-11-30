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
``storage.health`` (every minute: due probes), ``storage.usage_flush`` (5 min; also writes the cache's buffered
accesses), ``storage.usage_refresh`` and ``storage.multipart_cleanup`` (daily), ``storage.cache_maintain`` (see
below); ``maintenance.notifications`` prunes health records after 30 days.

The local cache
---------------
:mod:`cache` keeps remote files on this server (``data_dir/cache/storage/<asset_type>/<xx>/<id>.<ext>``, indexed by
``cache_entries``) so they play without another download and keep playing while their provider is down. It's never
scanned and never a library (``library_roots.create_root`` refuses Sonara's cache folder). Settings group
``storage_cache`` (``cache.settings(db)``, cached 15 s). The calls other code makes:

* ``cache.lookup(db, asset_type, asset_id, source_etag=...) -> Path | None``: ready, present and fresh (the ETag
  matches; not expired unless the source is unreachable). Counts a hit or miss per source location (once per file
  per ten minutes) and buffers the access. ``media.copies`` calls it for remote files.
* ``cache.record_access(db, "audio", audio_file_id)``: a play (``playback.record_event`` calls it when playback
  starts; ``media.local_file`` when it serves a cached copy). Cheap; with ``cache_on_play`` it queues an uncached
  remote file.
* ``cache.ensure(db, asset, reason=..., pin=False, wait=False) -> CacheEntry | None``: ``asset`` is an
  ``AudioFile``, ``VideoFile`` or ``Artwork`` on a remote location. ``wait=False`` queues ``storage.cache_fetch``;
  ``wait=True`` downloads now (use ``reason="transcode"`` or ``"stream"`` when a person is waiting: no rate limit,
  no background budget) and ``cache.path_of(entry)`` is the file. Reasons other than ``stream``, ``transcode``,
  ``pinned`` and ``manual`` count against ``storage.background_fetch_daily_gb``; analysis reasons are kept only
  for locations whose cache policy is ``always``.
* ``cache.adopt(db, audio, staged_path, reason=...)``: move a file just staged into the cache.
* ``cache.invalidate(db, asset_type, asset_id)``: the source's ETag or version changed (call it from scans and
  event intake); ``lookup`` refuses a mismatched ETag anyway, so a missed call never serves stale bytes.
* ``cache.repoint(db, audio)``: a verified migration switched the primary copy (same bytes): the cached copy
  follows it (and stops holding on to the old location), or is dropped when the new primary is local.
* ``cache.pin`` / ``cache.unpin`` / ``cache.pin_assets`` (``PinResult(pinned, queued)``), ``cache.evict(db,
  needed_bytes=..., include_pinned=False)``, ``cache.remove(db, entry_ids)``, ``cache.clear(db)``,
  ``cache.wants_cache(db, location)``.

One download per asset at a time (a Redis lock refreshed while it runs, plus the row in ``downloading``); queued
downloads share ``max_concurrent_downloads`` slots and retry when none is free. Writes made while downloading use
short sessions of their own with a lock timeout. Eviction: expired files, then LRU or LFU (``eviction``), files no
policy keeps before policy files (lowest priority first), never pinned files unless asked; ``max_size_gb`` and
``min_free_gb`` both hold. ``storage.cache_maintain`` (every ``prefetch_interval_minutes``, hourly without
prefetch, and once when the scheduler starts) reconciles the folder with the index, expires and shrinks
(``auto_cleanup``), queues pinned files that aren't cached, prefetches what the policies ask for (``cache_policies``:
frequent, favorites, playlist, artist, album, recent) and checks the threshold (``storage.cache_threshold_reached``
at 90% of the size or below the free-space minimum, once per crossing, re-armed under 80%).

The routing stub (:mod:`routing`) is replaced by the jobs builder and keeps its signatures.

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
