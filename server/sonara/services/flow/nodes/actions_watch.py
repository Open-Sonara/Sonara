"""Sonara Watch actions (Phase 37, spec §53.39, §53.40): follow or monitor an artist and monitor any release (WE's
``watch/monitors``), monitor a composition and create a discovery search (WS's ``watch/targets``), refresh a target,
release or artist, apply a monitoring profile to a target or as the person's default, pause or resume monitoring,
create a release reminder (WN's ``watch/reminders``), add a discovery to the wishlist (WD's ``watch/inbox``) and
generate a monitoring report (a ``watch_report`` job, ``watch/insights``).

Rules (WX8, WX35): every action calls the service its API route calls, with the route's permission (``library.stream``
for following, reminders and the Discovery Inbox; ``collections.use`` for monitoring, targets and reports) and the
person's caps. Personal and shared workflows act for their owner, only on their owner's follows, targets, reminders and
discoveries; system workflows choose the person ("For whom"). Jobs keep the step's origin (``collections/jobs.create``
stamps it), so what they cause later stays inside Flow's chain and depth limits. Test runs simulate every action.
Parts of Watch that aren't on the server yet make the step fail with ``not_supported`` and say which part.

Spec actions met by existing nodes: "Monitor artist" of a library artist (``action.collection.monitor_artist``),
"Apply monitoring profile" to a monitored artist or a collection (``action.collection.set_profile``), "Add playable
recording to playlist" (``action.playlist.add_track``), "Request authorized acquisition"
(``action.collection.acquire``, ``action.acquisition.queue``: quota ``acquisition``, the acquisition engine's
approvals, authorized sources and limits), "Request quality evaluation" (``action.quality.analyze``,
``action.quality.verify``), "Notify user" (``action.notify.in_app``) and "Create review item"
(``action.notify.request_review``).
"""

from __future__ import annotations

import json
from typing import TYPE_CHECKING, Any

from sonara.models import CollectionJob, User
from sonara.services.flow import expr
from sonara.services.flow.nodes import Field, NodeResult, Option, Produced, StepError, node
from sonara.services.flow.nodes import actions_collections as ac
from sonara.services.flow.nodes._common import AS_USER, quote, service_errors

if TYPE_CHECKING:
    import uuid

    from sonara.services.flow.runtime import RunContext

GROUP = "Watch"
PERIODS = {"week": "The last 7 days", "month": "The last 30 days", "year": "The last 365 days"}

ARTIST = Field("artist_id", "Artist", "artist", default="{{trigger.artist_id}}",
               help="A library artist; for one that isn't in the library, give its MusicBrainz id below.")  # fmt: skip
MBID = Field("musicbrainz_artist_id", "MusicBrainz artist id", "text",
             placeholder="{{trigger.collaborator_musicbrainz_artist_id}}")  # fmt: skip
RELEASE = Field("release_group_id", "Release", "release_group", required=True, default="{{trigger.release_group_id}}",
                help="The trigger's release, or one you choose (removed when the workflow is exported).")  # fmt: skip
TARGET = Field("target_id", "Monitoring target", "monitoring_target", required=True, default="{{trigger.target_id}}",
               help="One of the monitoring targets of the person this acts for.")  # fmt: skip
WHAT = (Option("artist", "A followed or monitored artist"), Option("target", "A monitoring target"),
        Option("release", "A monitored release"))  # fmt: skip


def _shown(field: Field, what: str) -> Field:
    """``field`` shown only when ``what`` is chosen."""
    return Field(field.key, field.label, field.type, required=field.required, expressions=field.expressions,
                 help=field.help, default=field.default, options=field.options, placeholder=field.placeholder,
                 show_if={"field": "what", "equals": what})  # fmt: skip


def _release(ctx: RunContext, config: dict[str, Any], user: User) -> uuid.UUID:
    """The release the step names, as the person it acts for may see it (their content restrictions; the action's
    own permission was checked by ``acting_person``: a reminder needs only ``library.stream``)."""
    from sonara.models import ReleaseGroup
    from sonara.services.watch import releases

    release_id = ac._uuid(config.get("release_group_id"), "release")
    group = ctx.db.get(ReleaseGroup, release_id)
    if group is None or not releases.may_see(ctx.db, user, group):
        raise StepError(
            "not_found", "That release doesn't exist, or the person this acts for can't see it.", retry=False
        )
    return release_id


def _release_title(ctx: RunContext, value: Any) -> str:
    found = ctx.entity("release", value) if value else None
    return quote(found.get("title")) if found else "the release"


def _target(ctx: RunContext, config: dict[str, Any], user: User) -> uuid.UUID:
    """The target the step names; it must be the person's own (another person's targets are private)."""
    from sonara.models import MonitoringTarget

    target_id = ac._uuid(config.get("target_id"), "monitoring target")
    found = ctx.db.get(MonitoringTarget, target_id)
    if found is None or found.user_id != user.id:
        raise StepError(
            "not_found", "That monitoring target doesn't exist, or it isn't one of yours.", retry=False
        )
    return target_id


def _follow_id(ctx: RunContext, config: dict[str, Any], user: User) -> uuid.UUID:
    """The person's follow of the artist the step names (``not_found`` when they neither follow nor monitor it)."""
    from sonara.models import Artist
    from sonara.services.collections import monitoring

    artist_id = ac._uuid(config.get("artist_id"), "artist")
    artist = ctx.db.get(Artist, artist_id)
    follow = monitoring.find_follow(ctx.db, user.id, artist) if artist is not None else None
    if follow is None:
        raise StepError(
            "not_found", "The person this acts for doesn't follow or monitor that artist.", retry=False
        )
    return follow.id


def _job_or_result(node: ac._JobAction, ctx: RunContext, config: dict[str, Any], found: Any,
                   kind: str) -> NodeResult:  # fmt: skip
    """A refresh answers with a job (waited for when asked) or ``{"checked_at": …}`` when it was just checked."""
    if isinstance(found, CollectionJob):
        return node.finish(ctx, config, ac._job_ref(found, found.kind))
    return NodeResult(output={"job_id": None, "state": "recently_checked", "kind": kind,
                              "result": dict(found or {})})  # fmt: skip


class _WatchAction(ac._PersonAction):
    group = GROUP


# --- following and monitoring --------------------------------------------------------------------------------------


@node
class FollowArtist(_WatchAction):
    type = "action.watch.follow_artist"
    label = "Follow artist"
    description = "Follows an artist (in the library or only on MusicBrainz) for news about their releases, and " \
                  "optionally monitors it too (monitoring needs collections.use and counts against the server's " \
                  "limits). Following never acquires anything."  # fmt: skip
    icon = "user-plus"
    permission = "library.stream"
    fields = (
        ARTIST, MBID,
        Field("name", "Name (for an artist not in the library)", "template", placeholder="{{trigger.collaborator}}"),
        Field("follow", "Follow", "boolean", default=True, expressions=False,
              help="Off: monitor without following (the artist isn't added to Following)."),
        Field("monitor", "Also monitor", "boolean", default=False, expressions=False),
        Field("mode", "Monitoring", "select", default="", expressions=False, options=ac.MODE.options,
              show_if={"field": "monitor", "equals": True}),
        Field("profile_id", "Monitoring profile", "collection_profile", help=ac.PROFILE.help,
              show_if={"field": "monitor", "equals": True}),
        Field("acquisition_mode", "When something is missing", "select", default="", expressions=False,
              options=ac.ACQUISITION.options, help=ac.ACQUISITION.help, show_if={"field": "monitor", "equals": True}),
        AS_USER,
    )  # fmt: skip
    produces = (Produced("follow_id", "text", "Follow"), Produced("artist_id", "text", "Artist"),
                Produced("followed", "boolean", "Followed"), Produced("monitoring", "text", "Monitoring mode"))  # fmt: skip
    emits = ("artist.followed", "artist.monitoring_enabled", "collection.created")

    def check(self, config: dict[str, Any], scope: str) -> list[tuple[str | None, str]]:
        problems = super().check(config, scope)
        if config.get("follow") is False and not config.get("monitor"):
            problems.append(("monitor", "Follow, monitor, or both."))
        return problems

    def describe(self, ctx: RunContext, config: dict[str, Any]) -> str:
        found = ctx.entity("artist", config.get("artist_id")) if config.get("artist_id") else None
        name = quote(found.get("name")) if found else quote(expr.to_text(config.get("name"))) if config.get(
            "name") else "the artist"  # fmt: skip
        verb = ("Follow and monitor" if config.get("monitor") else "Follow") if config.get("follow", True) is not False \
            else "Monitor"  # fmt: skip
        return f"{verb} {name}"

    def run(self, ctx: RunContext, config: dict[str, Any]) -> NodeResult:
        from sonara.schemas.collections import MonitorIn
        from sonara.services.watch import monitors

        monitor = bool(config.get("monitor"))
        follow = config.get("follow", True) is not False
        if not follow and not monitor:
            raise StepError("config_invalid", "Follow, monitor, or both.", retry=False)
        user = ac.acting_person(ctx, config, "collections.use" if monitor else "library.stream")
        artist_id = ac._optional_uuid(config, "artist_id", "artist")
        mbid = ac._optional_uuid(config, "musicbrainz_artist_id", "MusicBrainz artist id")
        if artist_id is None and mbid is None:
            raise StepError(
                "config_invalid", "Choose an artist or give a MusicBrainz artist id.", retry=False
            )
        if artist_id is not None and ctx.entity("artist", artist_id) is None:
            raise StepError("not_found", "That artist doesn't exist any more.", retry=False)
        name = expr.to_text(config.get("name")).strip()[:300] or None
        identity = monitors.ArtistIdentity(artist_id=artist_id, musicbrainz_artist_id=mbid, name=name)
        settings = ac._monitor_settings(config, MonitorIn, defaults={}) if monitor else None
        with service_errors():
            if follow:
                view = monitors.follow(ctx.db, user, identity, monitor=monitor, settings=settings)
            else:
                view = monitors.monitor(ctx.db, user, identity, settings or {})
        return NodeResult(output={"follow_id": str(view.id), "artist_id": str(view.artist_id) if view.artist_id else None,
                                  "followed": view.followed, "monitoring": view.monitoring})  # fmt: skip


@node
class MonitorRelease(_WatchAction):
    type = "action.watch.monitor_release"
    label = "Monitor any release"
    description = "Monitors a release from the catalog, in the library or not yet (a monitored release collection): " \
                  "it's refreshed, reminded of and completed as its acquisition mode, the server's switches and " \
                  "your permissions allow. Counts against the server's limit of monitored releases."  # fmt: skip
    icon = "disc-3"
    permission = "collections.use"
    fields = (RELEASE, ac.PROFILE, ac.ACQUISITION, AS_USER)
    produces = (
        Produced("collection_id", "text", "Collection"),
        Produced("release_group_id", "text", "Release"),
    )
    emits = ("collection.created", "collection.requirement_discovered")

    def describe(self, ctx: RunContext, config: dict[str, Any]) -> str:
        return f"Monitor {_release_title(ctx, config.get('release_group_id'))}"

    def run(self, ctx: RunContext, config: dict[str, Any]) -> NodeResult:
        from sonara.schemas.collections import ReleaseMonitorIn
        from sonara.services.watch import monitors

        user = ac.acting_person(ctx, config, "collections.use")
        release_id = _release(ctx, config, user)
        settings = ac._monitor_settings(config, ReleaseMonitorIn, defaults={})
        with service_errors():
            collection = monitors.monitor_release(ctx.db, user, release_id, settings)
        return NodeResult(output={"collection_id": str(collection.id), "release_group_id": str(release_id)})


VERSION_TYPES = (
    "cover",
    "nightcore",
    "daycore",
    "remix",
    "acoustic",
    "instrumental",
    "live",
    "slowed",
    "sped_up",
    "alternate_mix",
    "remaster",
    "re_recording",
)  # fmt: skip  (watch.compositions.VERSION_TYPES)


@node
class MonitorComposition(_WatchAction):
    type = "action.watch.monitor_composition"
    label = "Monitor song for new versions"
    description = "Watches a song (a composition) for new covers, remixes, nightcore and other versions in the " \
                  "catalog. What's found goes to the Discovery Inbox; nothing is acquired unless the target's " \
                  "acquisition mode and the server allow it."  # fmt: skip
    icon = "git-branch"
    permission = "collections.use"
    fields = (
        Field("composition_id", "Song (composition id)", "text", required=True,
              default="{{trigger.track.composition_id}}",
              help="The composition a track is confirmed to record (a track's composition_id)."),
        Field("version_types", "Versions", "multiselect", expressions=False,
              options=tuple(Option(v, v.replace("_", " ").capitalize()) for v in VERSION_TYPES),
              help="Empty: every kind of version."),
        Field("min_confidence", "Minimum confidence (0.5 to 1)", "number", min=0.5, max=1, expressions=False),
        Field("max_versions", "At most this many versions", "number", min=1, max=50, expressions=False),
        ac.PROFILE, AS_USER,
    )  # fmt: skip
    produces = (Produced("target_id", "text", "Monitoring target"), Produced("name", "text", "Name"))
    emits = ("watch.discovery_matched",)

    def describe(self, ctx: RunContext, config: dict[str, Any]) -> str:
        return "Monitor the song for new versions"

    def run(self, ctx: RunContext, config: dict[str, Any]) -> NodeResult:
        from sonara.services.watch import targets

        user = ac.acting_person(ctx, config, "collections.use")
        composition_id = ac._uuid(config.get("composition_id"), "composition id")
        filters: dict[str, Any] = {}
        types = [v for v in (config.get("version_types") or []) if v in VERSION_TYPES]
        if types:
            filters["types"] = types
        for key in ("min_confidence", "max_versions"):
            number = expr.to_number(config.get(key))
            if number is not None:
                filters[key] = number if key == "min_confidence" else int(number)
        data: dict[str, Any] = {"kind": "composition", "subject": {"composition_id": str(composition_id)},
                                "filters": filters}  # fmt: skip
        profile = ac._optional_uuid(config, "profile_id", "profile")
        if profile is not None:
            data["profile_id"] = profile
        with service_errors():
            view = targets.create(ctx.db, user, data, origin="flow")
        return NodeResult(output={"target_id": str(view.id), "name": view.name})


@node
class CreateSearch(_WatchAction):
    type = "action.watch.create_search"
    label = "Create discovery search"
    description = "Adds a discovery search: structured filters (genre, tag, primary_type, secondary_type, label, " \
                  "date_from, date_to, country, version_type, and provider musicbrainz or deezer) checked at most " \
                  "once a day within the server's limits. Matches go to the Discovery Inbox and start " \
                  "watch.discovery_matched."  # fmt: skip
    icon = "search"
    permission = "collections.use"
    fields = (
        Field("name", "Name", "template", required=True),
        Field("filters", "Filters (JSON)", "textarea", required=True, expressions=False,
              placeholder='{"genre": "synthwave", "primary_type": "album"}',
              help="The search's filters as the API takes them (see the API reference, Sonara Watch: discovery "
                   "searches). At least one of genre, tag, label or version_type. MusicBrainz's search can't filter "
                   "by composer: monitor a composition instead."),
        ac.PROFILE, AS_USER,
    )  # fmt: skip
    produces = (Produced("target_id", "text", "Monitoring target"), Produced("name", "text", "Name"))
    emits = ("watch.discovery_matched",)

    def _filters(self, config: dict[str, Any]) -> dict[str, Any]:
        raw = config.get("filters")
        if isinstance(raw, dict):
            return raw
        try:
            parsed = json.loads(str(raw or ""))
        except ValueError:
            raise StepError("config_invalid", "The filters aren't valid JSON.", retry=False) from None
        if not isinstance(parsed, dict) or not parsed:
            raise StepError("config_invalid", "The filters must be a JSON object with at least one filter.",
                            retry=False)  # fmt: skip
        return parsed

    def check(self, config: dict[str, Any], scope: str) -> list[tuple[str | None, str]]:
        problems = super().check(config, scope)
        try:
            self._filters(config)
        except StepError as exc:
            problems.append(("filters", exc.message))
        return problems

    def describe(self, ctx: RunContext, config: dict[str, Any]) -> str:
        return f"Create the discovery search {quote(expr.to_text(config.get('name')))}"

    def run(self, ctx: RunContext, config: dict[str, Any]) -> NodeResult:
        from sonara.services.watch import targets

        user = ac.acting_person(ctx, config, "collections.use")
        name = expr.to_text(config.get("name")).strip()[:300]
        if not name:
            raise StepError("config_invalid", "Give the search a name.", retry=False)
        data: dict[str, Any] = {
            "kind": "search",
            "subject": {},
            "filters": self._filters(config),
            "name": name,
        }
        profile = ac._optional_uuid(config, "profile_id", "profile")
        if profile is not None:
            data["profile_id"] = profile
        with service_errors():
            view = targets.create(ctx.db, user, data, origin="flow")
        return NodeResult(output={"target_id": str(view.id), "name": view.name})


# --- refreshing, profiles, pausing ---------------------------------------------------------------------------------


@node
class RefreshMonitoring(ac._JobAction):
    type = "action.watch.refresh"
    label = "Refresh monitoring"
    group = GROUP
    description = "Checks a monitoring target, a monitored release or a followed artist again soon, within the " \
                  "catalog request budget (something checked moments ago isn't asked again)."  # fmt: skip
    icon = "refresh-cw"
    permission = "collections.use"
    fields = (
        Field("what", "What", "select", default="target", expressions=False, options=WHAT),
        _shown(TARGET, "target"), _shown(RELEASE, "release"), _shown(ARTIST, "artist"),
        ac.WAIT, ac.WAIT_FOR, AS_USER,
    )  # fmt: skip
    produces = ac.JOB_PRODUCES
    emits = ("watch.catalog_changed", "release.discovered", "watch.discovery_matched")

    def describe(self, ctx: RunContext, config: dict[str, Any]) -> str:
        what = str(config.get("what") or "target")
        if what == "release":
            return f"Refresh {_release_title(ctx, config.get('release_group_id'))}"
        return "Refresh the artist's catalog" if what == "artist" else "Refresh the monitoring target"

    def run(self, ctx: RunContext, config: dict[str, Any]) -> NodeResult:
        from sonara.services.watch import monitors, targets

        user = ac.acting_person(ctx, config, "collections.use")
        what = str(config.get("what") or "target")
        with service_errors():
            if what == "release":
                found = monitors.refresh_release(ctx.db, user, _release(ctx, config, user))
            elif what == "artist":
                found = monitors.refresh(ctx.db, user, _follow_id(ctx, config, user))
            else:
                found = targets.refresh(ctx.db, user, _target(ctx, config, user))
        return _job_or_result(self, ctx, config, found, what)


@node
class ApplyProfile(_WatchAction):
    type = "action.watch.apply_profile"
    label = "Apply monitoring profile"
    description = "Gives a monitoring target a profile, or makes a profile the person's default monitoring profile " \
                  "(what isn't set on an artist, target or collection follows it). Artists and collections: " \
                  "Change monitoring profile. A profile that needs review can't be applied."  # fmt: skip
    icon = "sliders-horizontal"
    permission = "collections.use"
    fields = (
        Field("what", "To", "select", default="target", expressions=False,
              options=(Option("target", "A monitoring target"), Option("default", "Your default monitoring profile"))),
        _shown(TARGET, "target"),
        Field("profile_id", "Profile", "collection_profile", help="Empty: no profile."),
        AS_USER,
    )  # fmt: skip
    produces = (Produced("profile_id", "text", "Profile"),)
    emits = ("artist.monitoring_enabled",)

    def describe(self, ctx: RunContext, config: dict[str, Any]) -> str:
        return "Change your default monitoring profile" if config.get("what") == "default" else \
            "Change the monitoring target's profile"  # fmt: skip

    def run(self, ctx: RunContext, config: dict[str, Any]) -> NodeResult:
        from sonara.services.collections import base, monitoring
        from sonara.services.watch import preferences, targets

        user = ac.acting_person(ctx, config, "collections.use")
        profile_id = ac._optional_uuid(config, "profile_id", "profile")
        with service_errors():
            if profile_id is not None:
                monitoring.usable_profile(ctx.db, user, profile_id)  # yours or the server's, reviewed
            if config.get("what") == "default":
                preferences.update(ctx.db, user, {"default_profile_id": profile_id})
                if base.settings(ctx.db).monitoring_enabled:
                    monitoring.reresolve(ctx.db, user)
            else:
                targets.update(ctx.db, user, _target(ctx, config, user), {"profile_id": profile_id})
        return NodeResult(output={"profile_id": str(profile_id) if profile_id else None})


class _Pause(_WatchAction):
    verb = "pause"
    icon = "pause"
    permission = "collections.use"
    fields = (
        Field("what", "What", "select", default="artist", expressions=False, options=WHAT),
        _shown(ARTIST, "artist"), _shown(TARGET, "target"), _shown(RELEASE, "release"), AS_USER,
    )  # fmt: skip
    produces = (
        Produced("what", "text", "What"),
        Produced("id", "text", "Id"),
        Produced("state", "text", "State"),
    )

    def describe(self, ctx: RunContext, config: dict[str, Any]) -> str:
        what = str(config.get("what") or "artist")
        thing = _release_title(ctx, config.get("release_group_id")) if what == "release" else \
            ("the monitoring target" if what == "target" else "monitoring the artist")  # fmt: skip
        return f"{self.verb.capitalize()} {thing}"

    def run(self, ctx: RunContext, config: dict[str, Any]) -> NodeResult:
        from sonara.services.watch import monitors, targets

        user = ac.acting_person(ctx, config, "collections.use")
        what = str(config.get("what") or "artist")
        with service_errors():
            if what == "target":
                view: Any = getattr(targets, self.verb)(ctx.db, user, _target(ctx, config, user))
                return NodeResult(output={"what": what, "id": str(view.id), "state": view.state})
            if what == "release":
                collection = getattr(monitors, f"{self.verb}_release")(
                    ctx.db, user, _release(ctx, config, user)
                )
                return NodeResult(output={"what": what, "id": str(collection.id), "state": collection.state})
            follow = getattr(monitors, self.verb)(ctx.db, user, _follow_id(ctx, config, user))
        return NodeResult(output={"what": what, "id": str(follow.id), "state": follow.monitoring_state})


@node
class PauseMonitoring(_Pause):
    type = "action.watch.pause"
    label = "Pause monitoring"
    description = "Pauses monitoring an artist, a target or a release: nothing is checked or notified until it's " \
                  "resumed, and nothing is removed."  # fmt: skip
    emits = ("watch.monitoring_paused", "collection.updated")


@node
class ResumeMonitoring(_Pause):
    type = "action.watch.resume"
    label = "Resume monitoring"
    description = "Resumes monitoring an artist, a target or a release that was paused (one paused because the " \
                  "person was over the server's limit resumes only when there's room)."  # fmt: skip
    icon = "play"
    verb = "resume"
    emits = ("watch.monitoring_resumed", "collection.updated")


# --- reminders, discoveries, reports -------------------------------------------------------------------------------


@node
class CreateReminder(_WatchAction):
    type = "action.watch.create_reminder"
    label = "Create release reminder"
    description = "Reminds the person before a release (only releases with a known day get “days before” reminders; " \
                  "the others wait until the day is known). Reminders already set are kept."  # fmt: skip
    icon = "bell-plus"
    permission = "library.stream"
    fields = (
        RELEASE,
        Field("offsets", "Days before", "text", expressions=False, placeholder="7, 1, 0",
              help="Up to five, 0 to 365 (0: on release day). Empty: the person's own reminder settings."),
        AS_USER,
    )  # fmt: skip
    produces = (Produced("reminder_ids", "list", "Reminders"), Produced("count", "number", "How many"))
    emits = ("watch.release_approaching", "watch.release_due")

    def _offsets(self, config: dict[str, Any]) -> list[int] | None:
        raw = str(config.get("offsets") or "").strip()
        if not raw:
            return None
        try:
            values = sorted(
                {int(part) for part in raw.replace(";", ",").split(",") if part.strip()}, reverse=True
            )
        except ValueError:
            raise StepError("config_invalid", "Days before are whole numbers, separated by commas.",
                            retry=False) from None  # fmt: skip
        if not values or len(values) > 5 or any(not 0 <= v <= 365 for v in values):
            raise StepError("config_invalid", "Up to five reminders, each 0 to 365 days before.", retry=False)
        return values

    def check(self, config: dict[str, Any], scope: str) -> list[tuple[str | None, str]]:
        problems = super().check(config, scope)
        try:
            self._offsets(config)
        except StepError as exc:
            problems.append(("offsets", exc.message))
        return problems

    def describe(self, ctx: RunContext, config: dict[str, Any]) -> str:
        return f"Remind about {_release_title(ctx, config.get('release_group_id'))}"

    def run(self, ctx: RunContext, config: dict[str, Any]) -> NodeResult:
        from sonara.services.watch import reminders

        user = ac.acting_person(ctx, config, "library.stream")
        release_id = _release(ctx, config, user)
        offsets = self._offsets(config)
        with service_errors():
            views = reminders.create(ctx.db, user, release_id, offsets=offsets, origin="flow")
        return NodeResult(output={"reminder_ids": [str(v.id) for v in views], "count": len(views)})


@node
class DiscoveryToWishlist(_WatchAction):
    type = "action.watch.discovery_wishlist"
    label = "Add discovery to wishlist"
    description = "Adds something in the person's Discovery Inbox (a release, a version, a video…) to their " \
                  "wishlist, as the inbox's Wishlist button does. Nothing is downloaded."  # fmt: skip
    icon = "heart-plus"
    permission = "library.stream"
    fields = (
        Field("item_key", "Discovery", "text", required=True, default="{{trigger.item_key}}",
              help="The Discovery Inbox item key (watch.discovery_matched gives it; release keys are rg:<release id>)."),
        AS_USER,
    )  # fmt: skip
    produces = (Produced("item_key", "text", "Discovery"), Produced("result", "object", "Result"))

    def describe(self, ctx: RunContext, config: dict[str, Any]) -> str:
        return "Add the discovery to the wishlist"

    def run(self, ctx: RunContext, config: dict[str, Any]) -> NodeResult:
        from sonara.services.watch import inbox

        user = ac.acting_person(ctx, config, "library.stream")
        key = expr.to_text(config.get("item_key")).strip()
        if not key or len(key) > 200:
            raise StepError("config_invalid", "Give a Discovery Inbox item key.", retry=False)
        with service_errors():
            result = inbox.act(ctx.db, user, key, "wishlist")
        return NodeResult(output={"item_key": key, "result": result})


@node
class MonitoringReport(ac._JobAction):
    type = "action.watch.report"
    label = "Generate monitoring report"
    group = GROUP
    description = "Summarizes the person's monitoring for a period: upcoming releases of the artists they follow or " \
                  "monitor, what Watch discovered, reminders and monitoring activity (a job; with “Wait until it " \
                  "finishes” the report is the step's result, ready for a notification)."  # fmt: skip
    icon = "file-chart-column"
    permission = "collections.use"
    fields = (
        Field("period", "Period", "select", default="week", expressions=False,
              options=tuple(Option(k, v) for k, v in PERIODS.items())),
        ac.WAIT, ac.WAIT_FOR, AS_USER,
    )  # fmt: skip
    produces = ac.JOB_PRODUCES

    def describe(self, ctx: RunContext, config: dict[str, Any]) -> str:
        return (
            f"Generate a monitoring report ({PERIODS.get(str(config.get('period') or 'week'), '').lower()})"
        )

    def run(self, ctx: RunContext, config: dict[str, Any]) -> NodeResult:
        from sonara.services.collections import base, jobs

        user = ac.acting_person(ctx, config, "collections.use")
        period = str(config.get("period") or "week")
        if period not in PERIODS:
            raise StepError("config_invalid", "Choose a period.", retry=False)
        with service_errors():
            base.require_enabled(ctx.db)
            job, _created = jobs.create(ctx.db, "watch_report", collection=None, user=user,
                                        params={"user_id": str(user.id), "period": period},
                                        job_key=f"watch:report:{user.id}:{period}")  # fmt: skip
        return self.finish(ctx, config, ac._job_ref(job, "watch_report"))
