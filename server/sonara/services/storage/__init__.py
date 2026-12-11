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

Remote libraries
----------------
A library root on a remote location has ``path = "storage://<location id>"`` (``media.remote_root_path``,
``media.is_remote_root``); never pass it to ``Path``. ``library_roots.create_remote_root`` makes one. Code that used
to build ``safe_join(Path(root.path), relative)`` branches on ``media.is_remote_root(root)`` and keeps its old code
for folders. The helpers for the remote side (all in :mod:`media`):

* ``scan_adapter(db, location)``: the adapter background scans and imports use (the location's
  ``requests_per_second``, else ``storage.default_scan_rps``; ``max_concurrency``);
* ``object_info(db, root, relative) -> ObjectInfo | None`` (None only when the provider said "not found"; other
  errors raise: a failed request never means missing), ``unique_key(db, root, relative)``, ``free_bytes(db, root)``
  (disk space for folders, quota left for remote), ``check_writable(db, root, size=None) -> StorageLocation``
  (read-only, disabled, open circuit, quota), ``fetch_to(db, audio, target)`` (download the primary object);
* ``move_within(db, audio, new_relative) -> str``: organize inside the file's own managed, writable library. Folders:
  a rename, or a verified copy and removal (as before). Remote: a verified server-side copy, the row switches (same
  ids, new ETag), then the old object is deleted; if that delete fails the old key is recorded as a ``secondary``
  copy so scans never catalog it twice. The ``.lrc`` moves too and is never overwritten at the destination;
* ``rewrite_file(db, audio, edit) -> T``: change a file's bytes (tag writing). Remote (managed, writable only):
  staged, edited, uploaded under a temporary key and verified, then copied over the original; size, mtime, ETag and
  ``content_hash`` follow, and the cached copy is invalidated;
* ``delete_primary(db, audio, actor=, reason=)``: delete a remote library file's object because a person asked for
  it (merge with remove files, a compilation's "remove the original", Inbox undo). Audited; read-only refused.

``library.ingest.ingest_file(db, root, relative, path, stored=StoredObject)`` catalogs an object just uploaded with
``store_new`` from the local copy, without downloading it again. ``analysis.local_audio(db, audio, purpose=)`` is the
analysis side's ``local_file`` (folders: the file itself; remote: staged, budgeted). The scanner's remote side is
``scanner.list_remote`` (one complete paged listing, sorted into audio, sidecars, folder images and known copies),
``scanner.scan_object(db, root_id, key) -> str`` and ``scanner.queue_scan_object(db, root_id, key)`` (the
``library.scan_object`` task, for provider events).

Streaming
---------
``GET /tracks/{id}/stream`` goes through ``services/library/streaming.respond``, which keeps local libraries on
the old ``FileResponse`` path and hands everything else to ``media.stream_response(db, audio, request, user=...,
formats=..., allow_direct=...)``: copies in ``copies(purpose="stream")`` order, local files and cache hits as
files, remote copies through ``media.stream_object`` (a ``307`` to ``presign`` when the location streams direct,
after ``media.require_stream(user)``; otherwise :mod:`proxy`). A copy that raises ``StorageError`` is skipped for the
next one; nothing readable raises ``media.nothing_readable(...)``.

* :mod:`proxy`: ``proxy.respond(adapter, key, request, size=, etag=, last_modified=, media_type=)`` opens the object
  *before* answering (so failover is still possible), passes ``Range`` through, and streams via ``proxy.Pump``: a
  reader thread (no database session) and a bounded queue, closed on disconnect or a stalled client.
* FFmpeg never gets a URL: ``streaming.local_target(db, track, purpose=...)`` (audio) and
  ``media.staged_object(db, location, key, size=...)`` (videos and other objects) give it a local file.
* ``streaming.delivery(db, track, transcoding=, formats=)`` answers "how would this play" from the database, the
  circuit state and the cache index only (``/stream-info``).
* ``media.presigned_url(db, audio, user=...)``, ``media.direct_check(db, location)`` (a silent WAV for the browser's
  direct playback check), ``media.storage_detail(db, audio, actor=...)`` (``GET /tracks/{id}/storage``).
* :mod:`gateway` (Phase 34): a location with ``streaming_mode: "gateway"`` answers ``307`` to its cloud gateway
  (``deploy/cloud-gateway``, a Cloudflare Worker) with a signed playback token (``gateway.token_for``) instead of a
  presigned link; the Worker enforces the token's byte budget and reports usage to
  ``POST /storage/gateway/{location}/{usage|reserve}`` (HMAC-signed, idempotent by callback id).

Provider events: :mod:`events_intake` (``POST /storage/locations/{id}/events?token=…``) authenticates the token,
reads S3 event JSON or SNS envelopes and queues ``library.scan_object(root_id, key)`` per changed key.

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

Phase 34 (metering): :mod:`metering` records bytes delivered to listeners per user, device, media type, traffic
class (``purpose``) and delivery (``record_transfer``, Redis-buffered, flushed with ``storage.usage_flush``; direct
links as estimates), gives billing periods (``billing_period``) and what each delivery can enforce
(``capabilities``). :mod:`pricing` holds provider pricing profiles, presets and the cost engine (free allowances,
tiers, per account); :mod:`budgets` evaluates the ``storage_budget`` settings after every flush (allowances, the
emergency suspension read through ``costs.suspended``, background and replication allowances, transfer and
request alerts, the cache hit rate floor); :mod:`billing` keeps billed charges; :mod:`cloud_usage` builds the
Cloud Usage sections of ``GET /storage/usage``. A local-only server records and evaluates nothing.

Background transfers (Phase 34)
-------------------------------
:mod:`background` is the background transfer manager (settings group ``storage_background``, off by default). Work
that moves data in the background runs inside ``with background.transfer("<kind>"):`` (``replication``,
``migration``, ``scanning``, ``metadata``, ``fingerprinting``, ``analysis``, ``backups``, ``restores``, ``cache_warming``): adapters
take its bytes from the kind's Redis token bucket (``background.consume``). Before starting work of a kind, ask
``background.blocked_reason(db, kind)`` (a pause, its transfer window, remote streams; ``None``: go ahead). Jobs do
this before each item and pause with an ``error`` starting ``Waiting: ``; ``storage.jobs`` resumes them
(``background.resume_waiting``). ``background.job_slot`` caps jobs per kind when a worker claims one.

Sonara Flow
-----------
:mod:`automation` is what the storage nodes (``flow/nodes/actions_storage.py``) call: ``free_bytes`` /
``lowest_free_bytes`` (quota room, and a local folder's disk), the jobs seam (``create_migration``,
``create_replication``, ``queue_integrity``, ``restore_track``: the jobs package by its contract names, or
``NotSupported`` while it's missing) and ``cache_unavailable``. Phase 34 adds the bandwidth seams
(``remaining_bytes``, ``remaining_budget``, ``within_allowance``, ``service_function``/``require_function``) the
nodes in ``flow/nodes/actions_storage_cloud.py`` use to reach the variants, quota and metering services.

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

Routing and jobs
----------------
:mod:`routing` places new content (``place`` rules: ``choose_location``, ``choose_root``), runs ``on_import``
replication (``after_import``) and evaluates rule conditions over the storage field catalogue (Flow's operators,
periods in seconds). :mod:`jobs` (its docstring is the guide) holds migrations, replication, integrity checks,
tiering, archive restores and archived files; ``storage.jobs`` (every minute) and ``storage.integrity_sample``
(daily) drive them. Stub replaced by another builder: :mod:`cache` (cache builder) keeps its signatures.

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
