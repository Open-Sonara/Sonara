"""Sonara Flow (Phase 29): visual automation. This docstring is the developer guide.

Map of the package
==================

=====================  ==================================================================================
``expr.py``            The expression language (``{{ track.title | upper }}``): our own parser, no ``eval``.
``conditions.py``      Condition trees (``all`` / ``any`` / ``not`` / comparisons) and their operators.
``fields.py``          The condition **field catalogue** (``track.genre``, ``listening.play_count`` …).
``entities.py``        **Entity loaders**: ids → plain dicts as the workflow's owner sees them.
``context.py``         Expression roots, ``system.*`` values, the recursion origin context variable.
``nodes/``             The **node registry**: triggers, logic, transforms, actions (``nodes/base.py`` is the
                       interface).
``graph.py``           Graph structure, secrets in configs, validation.
``engine.py``          Executions and steps: tokens, loops, waits, retries, limits, recovery.
``intake.py``          Events from ``hooks.emit`` → ``flow_events`` → matched to workflows.
``schedule.py``        ``trigger.schedule`` next-run computation and firing.
``service.py``         Workflows, access rules, runs, webhooks, approvals (used by ``api/v1/flow.py``).
``portable.py``        Export, import with review, and workflow templates from the registry.
``views.py``           The API's JSON shapes.  ``maintenance.py``: ``flow.tick`` and ``flow.cleanup``.
=====================  ==================================================================================

Celery tasks (``worker/tasks.py``, queue ``flow``): ``flow.step`` (run one step), ``flow.match`` (match one
event), ``flow.dispatch`` (start queued runs), ``flow.tick`` (every minute) and ``flow.cleanup`` (daily).
Tests run them synchronously by draining the ``dispatched`` fixture (see ``tests/integration/flow_helpers.py``).


1. Adding an event trigger
==========================

Event triggers are generated, one ``trigger.<event>`` per entry of ``HOOK_EVENTS``
(``services/modules/manifest.py``). To add "track removed":

1. Add the event to ``HOOK_EVENTS`` with its scope and module permission::

       "track.removed": ("system", "library:read"),

   ``"user"`` events are about one person (pass ``user_id=`` to ``emit``); personal workflows only receive
   ``user`` events about their owner, and ``system`` events their owner's permissions allow (the mapping is
   ``hooks.person_permissions``: ``hooks.USER_PERMISSIONS`` plus ``hooks.EVENT_PERMISSIONS``). Changing ``HOOK_EVENTS`` changes the module protocol: regenerate
   ``docs/module-protocol-v1.json`` (see ``AGENTS.md``).
2. Emit it where it happens, inside the transaction that does it::

       hooks.emit(db, "track.removed", {"track_id": str(track.id), "file": name})

   ``emit`` never raises and costs one cached set lookup when no workflow listens. Name entities by
   ``<kind>_id`` keys: ``track_id`` makes ``trigger.track`` resolve through the ``track`` entity loader.
3. Describe it for the editor (label, group, payload types; ``nodes/triggers.py``)::

       describe_event("track.removed", "Track removed", "Library", {"track_id": "text", "file": "text"})

   Its node's ``produces`` then lists the payload keys plus the entity's fields (``ENTITY_PRODUCES``).

Every event trigger has an optional ``filter`` (a condition) evaluated before an execution is created. The
trigger's data (``trigger.*``) is the payload, plus ``user_id`` (the event's person, when it has one) and
``event: {id, type, at}``.

Module events (``trigger.module.<module_id>.<trigger_id>``, ecosystem builder) go through the same intake with
event type ``module.<module_id>.<trigger_id>``: call ``intake.record(db, event_type, payload, user_id)``.


2. Adding a condition field
===========================

One function in ``fields.py`` (or any module imported at startup, e.g. a ``fields_*.py`` next to it)::

    @field("track.bpm", "BPM", group="Audio characteristics", type="number", subject="track")
    def _bpm(ctx: EvalContext) -> Any:
        track = ctx.entity("track")
        return track.get("bpm") if track else None

* ``type`` is one of text, number, boolean, date, duration (seconds), bytes, list, enum; it decides the
  operators (``fields.OPERATORS``). Enums (and lists of known values) take ``options=(("value", "Label"), ...)``.
* ``subject`` is the entity the field reads (``track``, ``library``, ``user``; none for system values).
  ``entity`` is the kind of item its *values* name, so the editor offers a picker: ``track.playlist_ids`` holds
  playlist ids, so ``entity="playlist"``. Most track fields are one line: ``_track_field(id, label, group, type,
  key)`` reads ``key`` of the track entity, so conditions and ``{{trigger.track.<key>}}`` always agree.
* Return plain JSON (dates as ISO text) or ``None`` ("doesn't exist"). Never raise for missing data.
* ``ctx.entity("track")`` is the trigger's track — or the item ``logic.filter`` is testing. ``ctx.owner`` is
  whose listening counts (``None`` for system workflows). ``ctx.db``, ``ctx.now``, ``ctx.local_now()`` (the
  owner's time zone).
* Lazy ``system.*`` expression values: ``@system_value("free_bytes")`` in ``context.py`` style.


3. Adding an entity loader
==========================

In ``entities.py`` style::

    @entity("playlist", keys=("playlist_id",))
    def _playlist(db: Session, playlist_id: uuid.UUID, viewer: User | None) -> dict[str, Any] | None:
        playlist = db.get(Playlist, playlist_id)
        if playlist is None or (viewer is not None and not playlists.can_view(db, playlist, viewer)):
            return None
        return {"id": str(playlist.id), "name": playlist.name, "entry_count": playlist.entry_count}

Return ``None`` when it's missing *or hidden from the viewer*; ``viewer`` is ``None`` for system workflows.
Results are cached per step. Values that need a query of their own go in a ``LazyDict(base, {key: loader})``: a
plain dict whose lazy keys are computed on first read (whole-dict access, like JSON, computes them all). Never put
secrets in an entity. Add the fields it exposes to ``nodes/triggers.ENTITY_PRODUCES[kind]`` for autocomplete.

Events whose payload costs work to build (a milestone, the genres a track gained) check ``hooks.wanted(db, type)``
first: it's ``False`` without a query when nothing listens.


4. Adding an action
===================

Subclass ``NodeType`` (``nodes/base.py``), decorate with ``@node``, and add your module to
``nodes.BUILTIN_MODULES``. The built-in actions live in ``nodes/actions_<area>.py`` (library, discovery,
acquisition, playlists, playback, notify, system) and share ``nodes/_common.py``: ``person()`` with the ``AS_USER``
field and ``check_person()`` (whom an action acts for: the owner, or the named person in system workflows),
``track()``/``tracks()``/``ids()`` (entities as the owner sees them) and ``service_errors()`` (service exceptions →
step errors). Destructive actions take ``confirm_permanent`` and refuse to act until it's on::

    @node
    class AddToPlaylist(NodeType):
        type = "action.playlist.add_track"
        category = "action"                 # actions get an optional "error" output automatically
        group = "Playlists"
        label = "Add to playlist"
        description = "Adds the track to a playlist (skipped when it's already there)."
        icon = "list-plus"
        fields = (
            Field("playlist_id", "Playlist", "playlist", required=True),
            Field("track_id", "Track", "track", default="{{trigger.track.id}}"),
        )
        produces = (Produced("added", "boolean", "Added"),)
        permission = "playlists.create"     # the acting user must hold it when the node runs
        scopes = ("personal", "shared", "system")
        destructive = False                 # True: needs explicit options; imports force them off
        idempotent = True                   # safe to run again after a crash (see below)
        emits = ("playlist.updated",)       # events it can cause (static loop warnings)
        dry_run = "simulated"               # test runs call simulate() instead of run()
        quota = None                        # "acquisition": counts against daily_acquisitions; "insights": daily_insights

        def describe(self, ctx, config):    # what simulate() reports ("would")
            return f"Add “{track title}” to “{playlist name}”"

        def run(self, ctx: RunContext, config: dict[str, Any]) -> NodeResult:
            playlist = ...                  # call the existing service, with ctx.db
            if playlist is None:
                raise StepError("not_found", "The playlist is gone.", retry=False)
            ...
            return NodeResult(output={"added": True})

How it runs:

* ``config`` is resolved: defaults filled in, ``{{ }}`` rendered (a whole-value expression keeps its type),
  numbers/durations/booleans coerced, ``select`` values checked, secrets decrypted, required fields present.
  Condition fields stay trees: evaluate them with ``ctx.condition(tree, extra={"item": x})``.
* Who it acts as: ``ctx.owner`` (``None`` for system workflows, which act as the system). The engine has
  already checked ``permission``, ``scopes`` and that the owner still has ``flow.use``; call
  ``ctx.require("other.permission")`` for conditional needs. Use ``ctx.entity(kind, id)`` to load things *as
  the owner sees them* — never act on ids the owner couldn't see. The step's session has the owner's content
  restrictions applied.
* Transactions: ``ctx.db`` is the step's own transaction; your changes and the step's result commit together,
  and roll back together if you raise. ``hooks.emit`` inside it records the run as the event's origin
  (recursion protection) automatically.
* ``idempotent = True`` when every effect is in that transaction (rerunning after a crash is safe). Calls to
  the outside world (HTTP, files, players) make a node non-idempotent: after a crash it fails with
  ``interrupted`` and its retry policy decides.
* Failures: raise ``StepError(code, message, retry=...)``. Codes are stable strings (``not_found``,
  ``permission_missing``, ``config_invalid``, ``limit_reached:<what>`` …). ``retry=False`` skips the retry
  policy (bad configuration won't fix itself). Retries: per node ``config.retry = {attempts, backoff_s}``, or
  the workflow's ``options.retry`` for actions; backoff doubles, capped at an hour. When the ``error`` port
  is connected, the failure continues there with ``{error: {code, message}}``.
* Dry runs: ``dry_run = "simulated"`` (default for actions): ``simulate()`` returns
  ``{simulated: True, would: describe(...)}`` — override ``describe`` (or ``simulate``) to say exactly what
  would happen, without changing anything. ``"safe"``: read-only, really runs in tests. ``"skipped"``: not run.
* Waiting: return ``NodeResult(wait=Wait(until, data))`` to park the step (no worker is held); the engine
  calls ``resume(ctx, config, data | {"woken_by": "time" | "decision" | "child"})`` later.
* Outputs: plain JSON, at most 512 KB (secrets are scrubbed before storing). Downstream nodes read them as
  ``{{nodes.<node_id>.<key>}}``.
* Availability: override ``availability(db, user)`` to mark the node unavailable (with a reason) when an
  integration isn't configured; the catalogue shows it as ``available: false``.
* Static checks beyond the declared fields: ``check(config, scope)`` returns ``[(field, message)]``.

Logic, transform and trigger nodes follow the same interface (see ``nodes/logic.py``, ``nodes/transform.py``,
``nodes/triggers.py``). Module-provided nodes are registered at runtime with ``nodes.register_dynamic``.

Destructive actions: give "permanently …" options a boolean field named ``confirm_…`` (or containing ``permanent``
or ``delete``), default off, or list them in a ``confirm_fields`` class attribute. Imports and templates turn those
off (``portable.force_off``), so a shared workflow never deletes anything until its new owner turns it on.


5. Module-provided nodes
========================

``nodes/modules.py`` turns the ``automation`` section of enabled modules' manifests into node types:
``module.<module id>.<action id>`` (Sonara calls the module, signed, at ``POST /sonara/v1/automation/actions/<id>``)
and ``trigger.module.<module id>.<trigger id>`` (the module fires it with ``POST /api/v1/modules/self/automation/
events``, ``services/modules/automation.py``; event type ``module.<module id>.<trigger id>``). A disabled module, or
one without ``automation:actions`` / ``automation:triggers``, makes its nodes unavailable: the resolver returns
``None`` (drafts warn, publishing fails) and the catalogue lists them with the reason.


6. Storage nodes (Sonara Storage, Phase 31)
==========================================

``nodes/actions_storage.py``: system-only actions needing ``storage.manage`` (``action.storage.move``, ``copy``,
``replicate``, ``cache``, ``pin``, ``evict``, ``verify``, ``restore``, ``report``, and ``pause_acquisitions``, an alias of
the acquisition queue's pause) and the check ``logic.storage.free_space``. Location fields use the picker type
``storage_location`` (an entity field: export strips it, like other ids). They call
``services/storage/automation.py``, the seam to the storage jobs and cache services, and pass the running step's
origin to the jobs they create so the completion events keep recursion protection. Storage condition fields
(``track.storage_locations``, ``track.cached``, ``track.has_verified_replica``) read lazy keys of the track entity;
``system.storage_free_bytes`` is a ``system.*`` value. The seven ``storage.*`` triggers describe nested payloads with
dotted keys (``location.name``).


7. Sonara Collections nodes (Phase 35)
======================================

``nodes/actions_collections.py``: the collection actions (create, update, pause, resume, requirements, scan, catalog
refreshes, monitoring, profiles, what's missing, acquisition, previews, completion, replication, playback preference,
variants, reports). They call ``services/collections`` as the API routes do (access ``view``/``edit``/``manage``),
for the owner or the system workflow's ``as_user``; long work returns a job id or, with ``wait``, parks the step and
checks the job every minute (``Wait`` / ``resume``). The ``collection``, ``requirement`` and ``missing_recording``
entities and the Collections fields read ``services/collections/flow.py``; ``collection`` and
``collection_profile`` are picker types (export strips them), and so is ``quality_profile`` (Phase 36, Sonara
Quality profiles; ``services/quality/profiles.py``). Download jobs keep the requesting step's origin
(``download_jobs.origin``, ``collections.flow.stamp_origin``) and ``acquisition.run`` executes inside it, so a
workflow's downloads can't start a loop.

Sonara Watch (Phase 37) adds two picker types, ``release_group`` (a release group of the shared catalog, owned or
not; searched through ``GET /watch/releases``) and ``monitoring_target`` (one of the person's monitoring targets,
``GET /watch/targets``); export strips both. Its actions live in ``nodes/actions_watch.py`` and its events
(``watch.*``) in ``nodes/triggers.py``.

Sonara Migration (Phase 38) adds two picker types, ``migration_source`` (one of the person's migration sources,
``GET /migration/sources``) and ``migration_job`` (one of their migration jobs, ``GET /migration/jobs``); export
strips both. Its events (``migration.*``) live in ``nodes/triggers.py`` and its actions in
``nodes/actions_migrate.py``. Work a migration does runs inside its migration context (``context.current_migration``):
intake applies the job's automation policy (suppress, defer, allow selected, allow all) before matching, so an
import never fires a library's worth of workflows; ``event["migration"]`` tells workflows the event came from one.

Sonara Vault (Phase 40) adds three picker types, ``vault_policy``, ``vault_destination`` and ``vault_recovery_point``
(``GET /vault/choices/{policy|destination|recovery_point}``, ``vault.manage``); export strips all three. Its events
(``vault.*``) live in ``nodes/triggers.py``; its ten conditions (category ``condition``: "true"/"false", read-only)
and twelve actions in ``nodes/actions_vault.py``. Restoring takes two steps: a preview, then "Request authorized
restoration", which runs only after an Approval step on its path was approved by a ``vault.restore`` holder. Flow
can't override a protected operation's requirement (``vault.protection.guard`` refuses overrides from workflows).


8. Portable files and templates
===============================

``portable.py``: ``export`` (secrets, this server's ids and owner data removed and listed in ``needs_setup``),
``import_file`` (strict checks, a disabled unpublished workflow, destructive options off, the review) and workflow
templates from the registry (``template_items``, ``use_template``; template kind ``workflow`` in
``services/templates.py``). ``uv run python -m sonara.services.flow.portable FILE…`` checks files against the
catalogue.
"""
