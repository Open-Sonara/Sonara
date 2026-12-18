"""Sonara Blend's shared vocabulary (decisions §3, §14): the names every module, the API and the web use, with the plain
words people see.

The table vocabularies live in ``models/blend.py`` (migration 0093 keeps frozen copies) and are re-exported here, so
services import them from one place. ``GET /blends/options`` (:func:`options`) is what the website builds its choices
from, so it never keeps a copy of its own. ``tests/unit/test_blend_foundation.py`` compares all of them.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any

from sonara.models.blend import (
    ACTIVE_JOB_STATUSES,
    BLEND_MODES,
    BLEND_STATUSES,
    BLEND_TYPES,
    BLEND_WEIGHTINGS,
    CERTAINTIES,
    CHALLENGE_KINDS,
    COLLECTION_ROLES,
    CURATED_KINDS,
    DISCOVERY_STATUSES,
    EXCLUSION_KINDS,
    FEEDBACK_ASPECTS,
    INFLUENCE_KINDS,
    INVITE_ROLES,
    JOB_KINDS,
    JOB_ORIGINS,
    JOB_STATUSES,
    MEMBER_KINDS,
    MEMBER_ROLES,
    MEMBER_STATUSES,
    PROFILE_STATUSES,
    REASONS,
    RECAP_KINDS,
    SECTIONS,
    SNAPSHOT_KINDS,
    SUGGESTION_KINDS,
    SUGGESTION_STATUSES,
    TRIGGERS,
)

__all__ = [
    "ACTIVE_JOB_STATUSES",
    "ALGORITHM_VERSIONS",
    "AVAILABILITY_LABELS",
    "AVAILABILITY_MODES",
    "CADENCES",
    "CERTAINTIES",
    "CHALLENGE_KINDS",
    "COLLECTION_ROLES",
    "COLORS",
    "COMPATIBILITY_CATEGORIES",
    "CURATED_KINDS",
    "DISCOVERY_STATUSES",
    "EVENTS",
    "EXCLUSION_KINDS",
    "FAILURE_HINTS",
    "FEEDBACK_ASPECTS",
    "INFLUENCE_KINDS",
    "INVITE_ROLES",
    "JOB_KINDS",
    "JOB_LABELS",
    "JOB_ORIGINS",
    "JOB_OWNERS",
    "JOB_STATUSES",
    "MEMBER_KINDS",
    "MEMBER_STATUSES",
    "MIN_PARTICIPANTS",
    "MODES",
    "NEEDS",
    "NOTIFICATION_KINDS",
    "ORDERS",
    "POOLS",
    "PRIVATE_JOB_KINDS",
    "PROFILE_STATUSES",
    "PURPOSES",
    "REACTIONS",
    "REALTIME_TYPES",
    "REASONS",
    "RECAP_KINDS",
    "ROLES",
    "SECTIONS",
    "SIGNALS",
    "SNAPSHOT_KINDS",
    "STATUSES",
    "STEERS",
    "SUGGESTION_KINDS",
    "SUGGESTION_STATUSES",
    "SUPERSEDING",
    "SWITCHES",
    "SWITCH_DEFAULTS",
    "TRIGGERS",
    "TYPES",
    "VETO_RULES",
    "WARNINGS",
    "WEIGHTINGS",
    "Event",
    "Label",
    "event",
    "options",
    "warning",
]


@dataclass(frozen=True)
class Label:
    """What people see for a code: a name and one sentence about it."""

    label: str
    description: str = ""

    def out(self, code: str) -> dict[str, str]:
        return {"id": code, "label": self.label, "description": self.description}


# --- Blends ---------------------------------------------------------------------------------------------------------

TYPES: dict[str, Label] = {
    "duo": Label("Duo", "For two people."),
    "group": Label("Group", "For three or more people."),
    "family": Label(
        "Family", "For a household. Starts without explicit music; you choose what else stays out."
    ),
    "party": Label("Party", "Energetic music in an order that flows from one track to the next."),
    "discovery": Label("Discovery", "Mostly music that's new to the people in it."),
    "throwback": Label("Throwback", "Music from earlier years of everyone's listening."),
    "genre": Label("Genre", "Everyone's taste within the genres you pick."),
    "temporary": Label("Temporary", "Ends on a date you set."),
    "custom": Label("Custom", "You set every rule yourself."),
}
assert tuple(TYPES) == BLEND_TYPES
MIN_PARTICIPANTS: dict[str, int] = {
    "duo": 2,
    "group": 3,
    "family": 2,
}  # others: 2; fewer still works, with a hint

STATUSES: dict[str, Label] = {
    "active": Label("Active"),
    "paused": Label("Paused", "It doesn't refresh by itself."),
    "archived": Label("Archived", "Kept as it is: nothing changes until it's restored."),
    "expired": Label("Ended", "Its end date has passed. Restoring it needs a new date, or none."),
}
assert tuple(STATUSES) == BLEND_STATUSES

MODES: dict[str, Label] = {
    "maximum_compatibility": Label("Maximum compatibility", "Tracks everyone is likely to enjoy."),
    "balanced": Label("Balanced", "Shared favorites and each person's own."),
    "discovery": Label("Discovery", "Mostly music the participants don't know yet."),
    "comfort": Label("Comfort", "Only music someone here already knows and likes."),
    "equal_representation": Label("Equal representation", "Takes turns, so everyone gets the same share."),
    "experimental": Label("Experimental", "Music that connects different tastes."),
    "nostalgia": Label("Nostalgia", "Music from earlier years of everyone's listening."),
    "custom": Label("Custom", "Your own mix of sources."),
}
assert tuple(MODES) == BLEND_MODES

WEIGHTINGS: dict[str, Label] = {
    "equal": Label("Equal", "Everyone counts the same."),
    "compatibility_first": Label(
        "Compatibility first", "People whose taste is close to the others' count more."
    ),
    "listening_history": Label(
        "Listening history", "People who listen more count a little more, at most twice."
    ),
    "round_robin": Label("Round robin", "Picks are made for one person after the other."),
    "host_priority": Label("Host first", "The host's taste counts most. Nobody else is guaranteed a share."),
    "least_represented": Label(
        "Least represented first", "Whoever got least in the last playlists counts more now."
    ),
    "custom": Label("Custom", "You set how much each person counts. Nobody is guaranteed a share."),
}
assert tuple(WEIGHTINGS) == BLEND_WEIGHTINGS

POOLS: dict[str, Label] = {
    "shared_favorites": Label("Shared favorites"),
    "own_favorites": Label("Each person's favorites"),
    "recent": Label("Recently enjoyed"),
    "forgotten": Label("Forgotten favorites"),
    "similar_artists": Label("Similar artists"),
    "related_recordings": Label("Related recordings"),
    "discoveries": Label("New to everyone"),
    "bridges": Label("Connecting tastes"),
    "exploration": Label("Something different"),
}

AVAILABILITY_MODES: dict[str, Label] = {
    "everyone": Label("Everyone can play it", "Only tracks every participant may and can play."),
    "listener": Label("Whoever is listening can play it", "Each person sees the tracks they can play."),
    "anyone": Label("At least one person can play it"),
    "external": Label(
        "Known to a music service", "Also tracks that aren't in the library but can be found outside."
    ),
    "any": Label("Doesn't matter", "Any recording, playable or not."),
}
AVAILABILITY_LABELS: dict[str, str] = {  # what a listed track is for the person looking
    "local": "In your library",
    "remote": "In your library, stored remotely",
    "external": "Not in your library",
    "unavailable": "Can't be played right now",
}
ORDERS: dict[str, Label] = {
    "smooth": Label("Smooth", "Neighboring tracks fit in tempo, key and energy."),
    "shuffle": Label("Shuffled"),
    "alternate": Label("Alternating", "Takes turns between participants."),
    "best_first": Label("Best matches first"),
}
CADENCES: dict[str, Label] = {
    "manual": Label("Only when asked"),
    "daily": Label("Every day"),
    "weekly": Label("Every week"),
    "monthly": Label("Every month"),
}
VETO_RULES: dict[str, Label] = {
    "none": Label("No vetoes", "Votes only influence the next playlist."),
    "any": Label("One veto is enough", "A track leaves as soon as one person vetoes it."),
    "majority": Label("More than half must approve"),
    "unanimous": Label("Everyone must approve"),
    "host": Label("The host must approve"),
    "threshold": Label("Enough negative votes", "A track leaves when enough people dislike or veto it."),
}
REACTIONS = ("like", "love", "dislike", "skip")
STEERS = ("more", "less")
COLORS = 12  # the number of participant colors (blend_members.color is 0..COLORS-1; the website maps them to tokens)

# --- people ---------------------------------------------------------------------------------------------------------

ROLES: dict[str, Label] = {
    "owner": Label("Owner", "Runs the Blend and can hand it over or delete it."),
    "administrator": Label("Administrator", "Changes the rules and manages people."),
    "curator": Label("Curator", "Adds, pins and reorders tracks and approves suggestions."),
    "participant": Label("Participant", "Their taste counts; they vote and suggest."),
    "viewer": Label("Viewer", "Listens along. Nothing about them is used."),
    "guest": Label("Guest", "Takes part without an account, with the taste they entered."),
}
assert tuple(ROLES) == MEMBER_ROLES
NEEDS: dict[str, str] = {
    "view": "See the Blend and its playlist",
    "vote": "Vote",
    "suggest": "Suggest tracks",
    "curate": "Add, remove, pin and reorder tracks",
    "approve": "Approve suggestions",
    "take_part": "Take part with their music: start challenges and reconstructions, join goals",
    "generate": "Make a new playlist",
    "invite": "Invite people",
    "guest_links": "Make links for guests",
    "configure": "Change the Blend's settings",
    "manage_members": "Change roles and remove people",
    "manage_admins": "Make and remove administrators",
    "transfer": "Hand the Blend over",
    "delete": "Delete the Blend",
}

SWITCHES: dict[str, Label] = {  # ``blend_members.sharing`` (decisions §8.3)
    "artists": Label("Favorite artists", "Artists you like or play a lot."),
    "tracks": Label("Favorite tracks and albums", "Tracks and albums you like, rate or play."),
    "genres": Label("Genres and sound", "Genres, moods, languages, decades and how your music sounds."),
    "history": Label(
        "Listening history", "What you played. Off: only your likes, ratings and preferences count."
    ),
    "statistics": Label("Listening statistics", "Numbers about you: your share, plays and listening time."),
    "attribution": Label("Your name beside tracks", "Off: your taste still counts, without your name."),
    "historical": Label("Earlier years", "Music from more than 12 months ago, such as forgotten favorites."),
    "compatibility": Label("Musical compatibility", "Scores that compare your music with other people's."),
    "explicit_preference": Label(
        "Clean or explicit preference", "Whether you prefer clean or explicit versions."
    ),
    "private_sessions": Label(
        "Private listening sessions", "Plays from private sessions started since 1.14."
    ),
    "modules": Label("Modules", "Extensions of this server may work with your taste, without your name."),
}
SWITCH_DEFAULTS: dict[str, bool] = {code: code not in ("private_sessions", "modules") for code in SWITCHES}

# What a reader needs people's taste for (``taste.for_blend(purpose=…)``), and the switches a person must have on to be
# in the answer at all. Every other switch removes its part of what is returned, for every purpose.
PURPOSES: dict[str, tuple[str, ...]] = {
    "generation": (),
    "analysis": (),
    "compatibility": ("compatibility",),
    "statistics": ("statistics",),
    "historical": ("history", "historical"),
    "module": ("modules",),
}

COMPATIBILITY_CATEGORIES: dict[str, Label] = {
    "artists": Label("Artists"),
    "tracks": Label("Tracks", "The same recordings, or versions of the same song."),
    "genres": Label("Genres"),
    "subgenres": Label("Subgenres"),
    "eras": Label("Eras", "The decades your music is from."),
    "sound": Label("Sound", "Energy, danceability, tempo and mood."),
    "languages": Label("Languages"),
    "habits": Label("Listening habits", "How often you skip, finish and repeat tracks."),
    "recordings": Label("Versions", "Originals, remixes, live recordings and other versions."),
    "discovery": Label("Discovery", "How much new music you play."),
}

# --- what is told about a playlist ----------------------------------------------------------------------------------

WARNINGS: dict[str, str] = {
    "limited_history": "Some participants have little listening in Sonara yet, so likes and similar music count more "
    "for them.",
    "no_history": "Some participants have nothing in Sonara yet that says what they like.",
    "time_machine_off": "For some participants only the last 12 months of listening are known, because Time Machine "
    "is off.",
    "history_counting": "For some participants only the last 12 months of listening are known so far. Sonara is still "
    "counting their older listening.",
    "stale_profile": "Some participants' latest listening isn't counted yet.",
    "history_paused": "Some participants have paused their listening history.",
    "few_shared_interests": "The participants' tastes have little in common, so this leans on each person's own "
    "favorites.",
    "provider_unavailable": "A music service didn't answer, so there are fewer discoveries from outside the library.",
    "external_off": "Music from outside the library is turned off on this server.",
    "not_enough_tracks": "There weren't enough fitting tracks, so the playlist is shorter than you asked for.",
    "participants_paused": "Participants with a turned-off account aren't counted.",
    "restricted_hidden": "Some tracks aren't available to you.",
    "analysis_missing": "Some tracks haven't been analyzed yet, so their sound couldn't be compared.",
    "module_failed": "An extension didn't answer, so Sonara's own way was used.",
    "private_plays_unknown": "Private sessions from before Sonara 1.14 can't be told apart from other plays.",
}
_WARNINGS_WITH_SUBJECT = ("provider_unavailable", "module_failed")  # ``provider_unavailable:deezer``

REACHED_SCORES = (50, 75)  # overall compatibility thresholds that count as a milestone


def warning(code: str) -> dict[str, str]:
    """``{code, message}`` for a warning code; ``provider_unavailable:<name>`` and ``module_failed:<key>`` keep their
    subject in the code (ValueError for unknown codes)."""
    base, _, subject = code.partition(":")
    if base not in WARNINGS or (subject and base not in _WARNINGS_WITH_SUBJECT):
        raise ValueError(f"unknown Blend warning {code!r}")
    message = WARNINGS[base]
    if base == "provider_unavailable" and subject:
        message = f"{subject} didn't answer, so there are fewer discoveries from outside the library."
    return {"code": code, "message": message}


# Bump an area's version when its algorithm changes what it produces: stored results name the version that made them.
ALGORITHM_VERSIONS: dict[str, int] = {
    "profile": 1,
    "compatibility": 1,
    "generate": 1,
    "discover": 1,
    "influence": 1,
    "recap": 1,
    "artwork": 1,
}

# --- generation -----------------------------------------------------------------------------------------------------

TRIGGER_LABELS: dict[str, str] = {
    "created": "The Blend was created",
    "schedule": "Scheduled refresh",
    "join": "Someone joined",
    "leave": "Someone left",
    "taste": "Tastes changed",
    "new_music": "New music in the library",
    "manual": "Asked for",
    "flow": "Started by a workflow",
    "rules": "Settings changed",  # also used when a participant changes their switches: nobody can tell who or what
    "feedback": "Votes",
    "retry": "Tried again",
}
assert set(TRIGGER_LABELS) == set(TRIGGERS)
# Reasons that make a generation that is running out of date (it stops and one new one follows).
SUPERSEDING = ("join", "leave", "rules", "manual", "flow", "retry")

# Why a generation failed (``ctx.fail(message, code=…)``), and what people can do about it (``blends.last_error``).
FAILURE_HINTS: dict[str, str] = {
    "generation_failed": "Try again. If it keeps failing, ask the server's administrator to look at the worker's log.",
    "internal_error": "Try again. If it keeps failing, ask the server's administrator to look at the worker's log.",
    "temporary_problem": "Sonara tries again with the next refresh. You can also ask for a new playlist now.",
    "worker_stopped": "The server's worker stopped while it was working. Try again when it's running.",
    "not_available": "This server's worker is an older version. Ask the server's administrator to update it.",
    "no_participants": "Nobody in this Blend shares enough to make a playlist from. Invite someone, or change what you "
    "share under My privacy.",
    "no_tracks": "No track fits this Blend's rules. Loosen them, or add music to the library.",
    "empty_library": "Add music to the library, then ask for a new playlist.",
    # reconstructing a past playlist (BX)
    "no_history_then": "Pick another time. Everyone decides under My privacy whether their earlier years count, and an "
    "import can add listening from before Sonara.",
    "too_few_people": "Pick another time, or look for music you enjoyed instead of what you shared.",
    "nothing_found_then": "Pick a longer time, or look for something else.",
    # a challenge with questions from modules (BI)
    "no_questions": "Try again later, or pick one of the challenges Sonara has questions for itself.",
    "not_a_participant": "Somebody who takes part in the Blend can make the challenge.",
}

# The module of this package that registers each kind's handler, and its builder.
JOB_OWNERS: dict[str, str] = {
    "profile": "taste.profile",  # BT
    "compatibility": "taste.compatibility",  # BT
    "generate": "generate",  # BG
    "discover": "discover",  # BG
    "reconstruct": "reconstruct",  # BX
    "recap": "recaps",  # BX
    "influence": "influence",  # BX
    "challenge": "challenges",  # BI
    "artwork": "artwork",  # BL
    "member_cleanup": "members",  # BS
    "preview": "previews",  # BG
}
assert set(JOB_OWNERS) == set(JOB_KINDS)
JOB_LABELS: dict[str, str] = {
    "profile": "Updating a taste profile",
    "compatibility": "Comparing tastes",
    "generate": "Making the playlist",
    "discover": "Looking for new music",
    "reconstruct": "Reconstructing a past playlist",
    "recap": "Making a Blend Rewind",
    "influence": "Looking at what you discovered through each other",
    "challenge": "Making a challenge",
    "artwork": "Drawing the cover",
    "member_cleanup": "Removing a former participant's data",
    "preview": "Trying out other rules",
}
# Jobs other participants never see (they tell something about one person).
PRIVATE_JOB_KINDS = ("profile", "member_cleanup", "preview")

# --- signals (decisions §5.4): what Blend code says happened. Payload dataclasses: ``signals.py`` --------------------

SIGNALS = (
    "created", "updated", "archived", "restored", "deleted", "member_joined", "member_left", "member_removed",
    "role_changed", "owner_changed", "consent_changed", "generation_started", "generated", "generation_failed",
    "snapshot_created", "playlist_changed", "suggested", "approved", "rejected", "feedback_changed",
    "shared_favorite", "discovery_created", "discovery_liked", "compatibility_updated", "compatibility_reached",
    "track_unavailable", "track_available", "milestone", "recap_ready", "challenge_created", "invited",
    "invitation_closed",
)  # fmt: skip

# --- realtime (channel ``blend``: ids, version and status only) ------------------------------------------------------

REALTIME_TYPES = (
    "blend.created",  # {blend_id, version}
    "blend.updated",  # {blend_id, version, status}
    "blend.deleted",  # {blend_id}
    "blend.member.joined",  # {blend_id, version, member_id}
    "blend.member.left",  # {blend_id, version, member_id}
    "blend.playlist.updated",  # {blend_id, snapshot_id}
    "blend.track.suggested",  # {blend_id, suggestion_id, status}
    "blend.track.approved",  # {blend_id, suggestion_id, status}
    "blend.feedback.updated",  # {blend_id, again_in_s}: at most one every 5 s per Blend
    "blend.compatibility.updated",  # {blend_id}
    "blend.discovery.created",  # {blend_id, count}
    "blend.snapshot.created",  # {blend_id, snapshot_id, kind}
    "blend.generation.started",  # {blend_id, job_id}
    "blend.generation.completed",  # {blend_id, job_id, snapshot_id}
    "blend.generation.failed",  # {blend_id, job_id, code}
    "blend.invitation.updated",  # {blend_id, invitation_id, status}: to the invited person
    "blend.job.updated",  # {blend_id, job_id, kind, status, step, waiting_for, percent}: the jobs a person may see
)

# --- hook events (decisions §14; user scope, module permission ``playlists:read``) ------------------------------------

T, N, B, D, L = "text", "number", "boolean", "date", "list"


@dataclass(frozen=True)
class Event:
    """A ``blend.*`` hook event: its trigger label and description in Sonara Flow, and its payload keys with their Flow
    types. Sent once per participant with an account; the copies of one occurrence share ``occurrence_id``. Payloads
    carry ids, counts, states and day dates only (``events.clean`` refuses anything else)."""

    name: str
    label: str
    description: str
    payload: dict[str, str]


_ONE_EACH = "A workflow of the whole server gets it once per participant, with the same occurrence_id."
_BASE = {"blend_id": T, "occurrence_id": T}
_TRACK = {"recording_key": T, "track_id": T}

EVENTS: dict[str, Event] = {
    e.name: e
    for e in (
        Event("blend.created", "Blend created", f"You created a Blend. {_ONE_EACH}", {**_BASE, "type": T}),
        Event("blend.member_joined", "Someone joined a Blend", f"Someone joined one of your Blends. {_ONE_EACH}",
              {**_BASE, "participants": N}),
        Event("blend.member_left", "Someone left a Blend",
              f"Someone left one of your Blends or was removed. {_ONE_EACH}", {**_BASE, "participants": N}),
        Event("blend.refreshed", "Blend refreshed", f"A Blend you're in has a new playlist. {_ONE_EACH}",
              {**_BASE, "snapshot_id": T, "trigger": T, "tracks": N, "new_tracks": N}),
        Event("blend.generation_failed", "Blend refresh failed",
              f"A new playlist couldn't be made; the last one stays. {_ONE_EACH}", {**_BASE, "code": T}),
        Event("blend.track_suggested", "Track suggested in a Blend",
              f"Someone suggested a track. {_ONE_EACH}", {**_BASE, **_TRACK, "suggestion_id": T, "kind": T}),
        Event("blend.track_approved", "Track approved in a Blend",
              f"A suggested track was approved. {_ONE_EACH}", {**_BASE, **_TRACK, "suggestion_id": T}),
        Event("blend.shared_favorite", "Shared favorite found",
              f"Everyone who takes part likes the same track (once per track). {_ONE_EACH}",
              {**_BASE, **_TRACK, "participants": N}),
        Event("blend.compatibility_reached", "Musical compatibility reached",
              f"The Blend's musical compatibility reached 50 or 75 for the first time. {_ONE_EACH}",
              {**_BASE, "threshold": N, "score": N}),
        Event("blend.discovery_liked", "Blend discovery liked",
              "Another participant likes a discovery. Compare likes with participants to wait for everyone. "
              f"{_ONE_EACH}", {**_BASE, **_TRACK, "discovery_id": T, "likes": N, "participants": N, "state": T}),
        Event("blend.track_unavailable", "Blend track unavailable",
              f"A track of the Blend can't be played anymore. {_ONE_EACH}", {**_BASE, **_TRACK, "state": T}),
        Event("blend.track_available", "Blend track available",
              f"A track the Blend was waiting for is in the library now. {_ONE_EACH}", {**_BASE, **_TRACK}),
        Event("blend.milestone_reached", "Blend milestone reached",
              f"A Blend reached a milestone, such as 100 plays or its first year. {_ONE_EACH}",
              {**_BASE, "kind": T, "value": N, "date": D}),
        Event("blend.recap_ready", "Blend Rewind ready",
              f"The recap of a month, a year or all time is ready. {_ONE_EACH}",
              {**_BASE, "recap_id": T, "kind": T, "period_key": T}),
    )
}  # fmt: skip
assert len(EVENTS) == 14


def event(name: str) -> Event:
    try:
        return EVENTS[name]
    except KeyError:
        raise ValueError(f"unknown Blend event {name!r}") from None


# --- notifications (decisions §13; built by BA) ----------------------------------------------------------------------

NOTIFICATION_KINDS: dict[str, Label] = {
    "invitation": Label("Invitations", "Someone invites you to a Blend."),
    "member_joined": Label("New participants"),
    "refreshed": Label("New playlists", "The Blend has a new playlist."),
    "discoveries": Label("Discoveries", "New music was found for the Blend."),
    "suggestion": Label("Suggestions", "Someone suggests a track."),
    "shared_favorite": Label("Shared favorites", "Everyone likes the same track."),
    "vote_result": Label("Voting results"),
    "compatibility": Label("Compatibility milestones"),
    "recap": Label("Blend Rewind", "A recap is ready."),
    "available": Label("Now in the library", "A track you were waiting for can be played."),
    "expiring": Label("Ending soon", "The Blend ends in a few days."),
    "problem": Label("Problems", "A playlist couldn't be made (owner and administrators)."),
    "ownership": Label("Ownership", "A Blend was handed over to you."),
    "message": Label("Messages from workflows", "What a participant's Sonara Flow workflow tells the Blend."),
}
NOTIFICATIONS_OFF = ("refreshed", "member_joined")  # off until a person turns them on


def _labels(values: dict[str, Label]) -> list[dict[str, str]]:
    return [label.out(code) for code, label in values.items()]


def options() -> dict[str, Any]:
    """The vocabularies a client needs to show and change a Blend (``GET /blends/options`` adds defaults and limits)."""
    return {
        "types": [{**label.out(code), "min_participants": MIN_PARTICIPANTS.get(code, 2),
                   "max_participants": 2 if code == "duo" else None} for code, label in TYPES.items()],
        "statuses": _labels(STATUSES),
        "modes": _labels(MODES),
        "weightings": _labels(WEIGHTINGS),
        "pools": _labels(POOLS),
        "availability": _labels(AVAILABILITY_MODES),
        "orders": _labels(ORDERS),
        "cadences": _labels(CADENCES),
        "veto_rules": _labels(VETO_RULES),
        "roles": _labels(ROLES),
        "needs": [{"id": code, "label": label} for code, label in NEEDS.items()],
        "switches": [{**label.out(code), "default": SWITCH_DEFAULTS[code]} for code, label in SWITCHES.items()],
        "compatibility_categories": _labels(COMPATIBILITY_CATEGORIES),
        "notification_kinds": [{**label.out(code), "default": code not in NOTIFICATIONS_OFF}
                               for code, label in NOTIFICATION_KINDS.items()],
        "triggers": [{"id": code, "label": label} for code, label in TRIGGER_LABELS.items()],
        "job_kinds": [{"id": code, "label": label} for code, label in JOB_LABELS.items()],
        "colors": COLORS,
    }  # fmt: skip
