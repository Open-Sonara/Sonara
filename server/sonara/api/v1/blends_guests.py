"""Sonara Blend (Phase 42), guests (builder BQ).

``/blends/{id}/guests...`` is for the people who run a Blend: their links and who came with them (need ``guest_links``).

``/public/blends/...`` (:data:`public_router`) is for guests, who have no account: the only routes of Blend without a
sign-in. A cookie or API key is never looked at there. ``services/blend/guests.py`` decides who gets in (:data:`Reading`,
:data:`Changing`, :data:`Leaving`), every answer is one of ``schemas/blend_guests.py``, bodies are capped before they are read,
and addresses and guests are rate limited. Tokens travel in the body (a link's) or in the header ``X-Blend-Guest`` (a
guest's own), never in an address.
"""

from __future__ import annotations

import uuid
from collections.abc import Callable, Coroutine
from typing import Annotated, Any

from fastapi import APIRouter, Depends, Header, Query, Request, Response
from fastapi.routing import APIRoute

from sonara.api.blend_common import (
    BlendUser,
    blends_router,
    limit_guest,
    limit_invitations,
    limit_join,
    participant_out,
    refuse_demo,
)
from sonara.api.deps import DB, ClientIP, Limiter
from sonara.core.errors import SonaraError
from sonara.schemas.blend_guests import (
    GuestAnswersOut,
    GuestArtistOut,
    GuestAsked,
    GuestBlendOut,
    GuestChoicesOut,
    GuestImportIn,
    GuestImportOut,
    GuestInvitationIn,
    GuestInvitationOut,
    GuestJoinedOut,
    GuestJoinIn,
    GuestLimits,
    GuestLinkCreate,
    GuestLinkCreated,
    GuestLinkOut,
    GuestMeOut,
    GuestMusicIn,
    GuestMusicOut,
    GuestOptionsOut,
    GuestOut,
    GuestRatingIn,
    GuestsOut,
    GuestTrackOut,
    GuestTracksOut,
    GuestUpdateIn,
    GuestVoteIn,
    GuestVoteOut,
    GuestVotesOut,
)
from sonara.services import audit
from sonara.services.blend import access, config, feedback, guest_page, guests, naming, period
from sonara.services.blend.guests import Found, Guest

router = blends_router()


# --- for the people who run a Blend ---------------------------------------------------------------------------------


@router.get("/{blend_id}/guests")
def blends_guests_list(blend_id: uuid.UUID, db: DB, user: BlendUser) -> GuestsOut:
    """The guests of a Blend, its open guest links (without the links themselves) and what's possible. Anonymous guests
    come last, without the moment they joined."""
    blend, granted = access.get_blend(db, user, blend_id, "guest_links", archived_ok=True)
    limits = config.settings(db)
    people = naming.people(db, blend, user).present
    listed = []
    for member, row in guests.guests_of(db, blend):
        if member.id not in people:  # their time ended this moment
            continue
        shown = participant_out(people[member.id])
        listed.append(
            GuestOut(
                member_id=member.id, name=shown["name"], color=shown["color"], anonymous=member.anonymous,
                joined_at=None if member.anonymous else member.joined_at, expires_at=row.expires_at,
                last_seen_on=(
                    period.day_of(blend, row.last_seen_at) if row.last_seen_at and not member.anonymous else None
                ),  # the Blend's day
                # not for anyone whose name isn't shown: it would change in the moment their ratings begin to count
                added_music=None if feedback.hidden(member) else not guests.stored(row).empty,
            )
        )  # fmt: skip
    listed.sort(key=lambda g: (g.anonymous, str(g.member_id) if g.anonymous else ""))  # the others as joined
    return GuestsOut(
        available=limits.guests_enabled,
        allow_guests=blend.allow_guests,
        can_create=limits.guests_enabled and blend.allow_guests and granted.guest_links and blend.type != "duo",
        limits=GuestLimits(
            max_guests=limits.guests_per_blend, max_days=limits.guest_max_days,
            default_hours=min(guests.DEFAULT_HOURS, limits.guest_max_days * 24), max_open_links=guests.OPEN_LINKS,
        ),
        links=[GuestLinkOut.model_validate(link) for link in guests.open_links(db, blend)],
        guests=listed,
    )  # fmt: skip


@router.post("/{blend_id}/guests", status_code=201)
def blends_guests_invite(
    blend_id: uuid.UUID, body: GuestLinkCreate, db: DB, user: BlendUser, limiter: Limiter
) -> GuestLinkCreated:
    """Make a link for people without an account. It's shown this once."""
    blend, granted = access.get_blend(db, user, blend_id, "guest_links", lock=True)
    refuse_demo(user)
    limit_invitations(limiter, user)
    made = guests.create_link(
        db, blend, made_by=granted.member_id, hours=body.expires_in_hours, max_uses=body.max_uses
    )
    audit.record(db, "blend.guest_link.create", actor=user, target_type="blend", target_id=blend.id,
                 details={"expires_at": made.row.expires_at.isoformat(), "max_uses": body.max_uses})  # fmt: skip
    return GuestLinkCreated(link=GuestLinkOut.model_validate(made.row), path=made.path)


@router.delete("/{blend_id}/guests/links/{link_id}", status_code=204)
def blends_guests_revoke_link(blend_id: uuid.UUID, link_id: uuid.UUID, db: DB, user: BlendUser) -> Response:
    """Take a guest link back. Guests who already joined with it stay until their time is over or someone removes them."""
    blend, _ = access.get_blend(db, user, blend_id, "guest_links", lock=True, archived_ok=True)
    guests.revoke_link(db, blend, link_id)
    audit.record(db, "blend.guest_link.revoke", actor=user, target_type="blend", target_id=blend.id)
    return Response(status_code=204)


@router.delete("/{blend_id}/guests/{member_id}", status_code=204)
def blends_guests_remove(blend_id: uuid.UUID, member_id: uuid.UUID, db: DB, user: BlendUser) -> Response:
    """End a guest's access now. What they entered and their votes are deleted."""
    blend, _ = access.get_blend(db, user, blend_id, "guest_links", lock=True, archived_ok=True)
    guests.revoke(db, blend, guests.get_member(db, blend, member_id), actor=user)
    audit.record(db, "blend.guest.remove", actor=user, target_type="blend", target_id=blend.id)
    return Response(status_code=204)


# --- for guests -----------------------------------------------------------------------------------------------------

MAX_BODY = 1024 * 1024  # 250,000 characters of a list, also when JSON has to escape many of them


class GuestBodyTooLarge(SonaraError):
    status_code, code = 413, "payload_too_large"


class _CappedRoute(APIRoute):
    """Reads at most :data:`MAX_BODY` of a request: someone without an account must not make the server hold more."""

    def get_route_handler(self) -> Callable[[Request], Coroutine[Any, Any, Response]]:
        handle = super().get_route_handler()

        async def capped(request: Request) -> Response:
            declared = request.headers.get("content-length", "")
            body = b""
            if declared.isdigit() and int(declared) > MAX_BODY:
                raise GuestBodyTooLarge("This is too large.")
            async for chunk in request.stream():
                body += chunk
                if len(body) > MAX_BODY:
                    raise GuestBodyTooLarge("This is too large.")
            request._body = body  # what ``Request.body`` and the route's own parsing return
            return await handle(request)

        return capped


public_router = APIRouter(prefix="/public/blends", tags=["blends", "public"], route_class=_CappedRoute)

GuestToken = Annotated[str | None, Header(alias="X-Blend-Guest", description="The guest's own token.")]


def _found(db: DB, limiter: Limiter, ip: ClientIP, x_blend_guest: GuestToken = None) -> Found | None:
    found = guests.find(db, x_blend_guest)
    limit_guest(limiter, ip, found[1].id if found is not None else None)
    return found


Leaving = Annotated[Found | None, Depends(_found)]


def _reading(db: DB, found: Leaving) -> Guest:
    return guests.enter(db, found)


def _changing(db: DB, found: Leaving) -> Guest:
    return guests.enter(db, found, change=True)


Reading = Annotated[Guest, Depends(_reading)]
Changing = Annotated[Guest, Depends(_changing)]


def _artists(track: guest_page.Shown) -> list[GuestArtistOut]:
    return [GuestArtistOut(name=name, ref=ref) for name, ref in track.artists]


def _me(db: DB, guest: Guest) -> GuestMeOut:
    given = guests.stored(guest.row)
    return GuestMeOut(
        blend=GuestBlendOut(ref=guests.blend_ref(guest.blend), name=guest.blend.name,
                            cover=guests.cover(db, guest.blend)),
        name=guest.name,
        choices=GuestChoicesOut(attribution=bool(guest.member.sharing.get("attribution")),
                                compatibility=bool(guest.member.sharing.get("compatibility")),
                                anonymous=guest.member.anonymous),
        until=guest.row.expires_at,
        can_vote=guest.can_decide,
        playlist_at=guest.blend.last_generated_at,
        music=GuestMusicOut(
            artists=[GuestArtistOut(name=a.name, ref=guest_page.artist_ref(guest, a.name, a.id)) for a in given.artists],
            genres=guest_page.genre_slugs(db, given.genres),
            answers=GuestAnswersOut(**given.answers.model_dump()),
            list_tracks=len(given.tracks), profile=given.document is not None,
            ratings=len(guests.rated(guest.row)),
        ),
    )  # fmt: skip


@public_router.post("/invitation")
def guest_invitation(body: GuestInvitationIn, db: DB, limiter: Limiter, ip: ClientIP) -> GuestInvitationOut:
    """What a guest link leads to, before anything is agreed to. Nobody in the Blend is named."""
    limit_join(limiter, ip)
    seen = guests.preview(db, body.token)
    return GuestInvitationOut(
        ref=seen.ref, name=seen.name, cover=seen.cover, until=seen.until, full=seen.full, votes=seen.votes,
        consent_version=seen.consent_version,
        asked=GuestAsked(attribution=seen.attribution, compatibility=seen.compatibility),
    )  # fmt: skip


@public_router.post("/join", status_code=201)
def guest_join(body: GuestJoinIn, db: DB, limiter: Limiter, ip: ClientIP) -> GuestJoinedOut:
    """Take part as a guest. The answer holds the guest's token, this once."""
    limit_join(limiter, ip)
    guest, token = guests.join(
        db, body.token, name=body.name, attribution=body.choices.attribution,
        compatibility=body.choices.compatibility, anonymous=body.choices.anonymous,
        consent_version=body.consent_version,
    )  # fmt: skip
    return GuestJoinedOut(token=token, me=_me(db, guest))


@public_router.get("/me")
def guest_me(db: DB, guest: Reading) -> GuestMeOut:
    """The Blend, your choices and what you entered."""
    return _me(db, guest)


@public_router.patch("/me")
def guest_update(body: GuestUpdateIn, db: DB, guest: Changing) -> GuestMeOut:
    """Change your name or choices. They apply at once."""
    guests.update_details(db, guest, name=body.name, attribution=body.attribution, compatibility=body.compatibility,
                          anonymous=body.anonymous)  # fmt: skip
    return _me(db, guest)


@public_router.delete("/me", status_code=204)
def guest_leave(db: DB, found: Leaving) -> Response:
    """Leave, and delete your name, what you entered and your votes. Also possible after the Blend ended and while guests
    are turned off."""
    guests.leave(db, found)
    return Response(status_code=204)


@public_router.get("/me/options")
def guest_options(db: DB, guest: Reading) -> GuestOptionsOut:
    """What you can choose from: the same on every server."""
    return GuestOptionsOut.model_validate(guest_page.options(db))


@public_router.patch("/me/music")
def guest_music(body: GuestMusicIn, db: DB, guest: Changing) -> GuestMeOut:
    """Store favorite artists, genres and answers; parts that aren't sent stay."""
    guest_page.save(
        db, guest,
        artists=None if body.artists is None else [(a.name, a.ref) for a in body.artists],
        genres=body.genres, answers=None if body.answers is None else body.answers.values(), clear=body.clear,
    )  # fmt: skip
    return _me(db, guest)


@public_router.post("/me/music/import")
def guest_import(body: GuestImportIn, db: DB, guest: Changing) -> GuestImportOut:
    """Bring a list of tracks (text, CSV or M3U) or a Sonara taste profile. It replaces the one before."""
    done = guest_page.import_music(db, guest, body.text)
    return GuestImportOut(kind=done.kind, tracks=done.tracks, skipped=done.skipped, me=_me(db, guest))


@public_router.get("/me/tracks")
def guest_tracks(
    db: DB,
    guest: Reading,
    after: Annotated[int, Query(ge=0, le=10_000)] = 0,
    limit: Annotated[int, Query(ge=1, le=200)] = 50,
) -> GuestTracksOut:
    """The playlist: titles, artists and covers. Nothing in it can be played here."""
    page = guest_page.playlist(db, guest, after=after, limit=limit)
    return GuestTracksOut(
        items=[
            GuestTrackOut(
                ref=t.ref, title=t.title, artists=_artists(t), album=t.album, cover=t.cover, duration_ms=t.duration_ms,
                rating=page.ratings.get(t.key), for_you=guest_page.for_guest(guest, t),
            )
            for t in page.tracks
        ],
        next=page.next,
    )  # fmt: skip


@public_router.put("/me/ratings", status_code=204)
def guest_rate(body: GuestRatingIn, db: DB, guest: Changing) -> Response:
    """Rate a track of the playlist (null: take it back)."""
    guest_page.rate(db, guest, body.ref, body.rating)
    return Response(status_code=204)


@public_router.get("/me/votes")
def guest_votes(db: DB, guest: Reading) -> GuestVotesOut:
    """What is being voted on, and how what you voted on ended."""
    return GuestVotesOut(
        can_vote=guest.can_decide,
        items=[
            GuestVoteOut(
                ref=v.track.ref, title=v.track.title, artists=_artists(v.track), cover=v.track.cover, version=v.version,
                vote=v.vote, outcome=v.outcome,
            )
            for v in guest_page.votes(db, guest)
        ],
    )  # fmt: skip


@public_router.put("/me/votes", status_code=204)
def guest_vote(body: GuestVoteIn, db: DB, guest: Changing) -> Response:
    """Vote on something that is open (null: take it back)."""
    guest_page.vote(db, guest, body.ref, body.vote)
    return Response(status_code=204)
