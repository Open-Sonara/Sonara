"""Helpers shared by the built-in actions (``actions_*.py``): who an action acts for, resolving the entities it
works on as that person sees them, and turning service errors into step errors.

Rules every built-in action follows (see the developer guide in ``sonara/services/flow/__init__.py``):

* Call the existing service function, with ``ctx.db``, exactly as its API route does; never repeat its logic
  or skip its checks.
* Personal and shared workflows act as their owner. Actions that need a person (playlists, playback, a wishlist,
  discovery feedback) take an ``as_user`` field in **system** workflows only (:data:`AS_USER`, :func:`person`,
  :func:`check_person`); that person must hold the permission too.
* Entities come from ``{{trigger.*}}`` or pickers and are loaded as the owner sees them (:func:`track`), so a
  workflow never acts on something its owner couldn't open.
* Service errors become :class:`StepError` with a stable code (:func:`service_errors`).
"""

from __future__ import annotations

import uuid
from collections.abc import Iterator
from contextlib import contextmanager
from typing import TYPE_CHECKING, Any

from sonara.core.errors import (
    Conflict,
    Forbidden,
    NotFound,
    PathNotAllowed,
    RateLimited,
    ServiceUnavailable,
    SonaraError,
    ValidationFailed,
)
from sonara.models import Track, User
from sonara.services.flow.entities import as_uuid
from sonara.services.flow.nodes.base import Field, StepError

if TYPE_CHECKING:
    from sonara.services.flow.runtime import RunContext

# the person a system workflow's action acts for (personal and shared workflows act for their owner)
AS_USER = Field(
    "as_user", "For whom (system workflows)", "user",
    help="System workflows act as the system: choose whose playlists, devices or preferences this changes. "
         "Personal and shared workflows always act for their owner; leave it empty there.",
)  # fmt: skip
TRACK = Field("track_id", "Track", "track", required=True, default="{{trigger.track.id}}")
MAX_ITEMS = 1000


def check_person(config: dict[str, Any], scope: str, key: str = "as_user") -> list[tuple[str | None, str]]:
    """Static check for :data:`AS_USER`: required in system workflows, refused elsewhere."""
    value = config.get(key)
    if scope == "system" and (value is None or value == ""):
        return [(key, "System workflows choose the person this acts for.")]
    if scope != "system" and value not in (None, ""):
        return [(key, "Only system workflows choose a person: this workflow acts for its owner.")]
    return []


def person(
    ctx: RunContext, config: dict[str, Any], *, permission: str | None = None, key: str = "as_user"
) -> User:
    """Who the action acts for: the owner, or in a system workflow the chosen person (who must be an active
    person, not a demo guest, and hold ``permission``). In system workflows that person's content restrictions
    are applied to the step's session from here on."""
    from sonara.services import demo, restrictions

    if not ctx.is_system:
        if ctx.owner is None:  # pragma: no cover - the engine checks this before running a node
            raise StepError("permission_missing", "The workflow has no owner.", retry=False)
        if permission:
            ctx.require(permission)
        return ctx.owner
    user_id = as_uuid(config.get(key))
    if user_id is None:
        raise StepError("config_invalid", "System workflows choose the person this acts for.", retry=False)
    user = ctx.db.get(User, user_id)
    if user is None or user.kind != "person" or not user.is_active:
        raise StepError("not_found", "That person doesn't exist or their account is disabled.", retry=False)
    if demo.is_guest(user):
        raise StepError("demo_restricted", "Automations can't act for demo guests.", retry=False)
    if permission and not user.has_permission(permission):
        raise StepError("permission_missing", f"{user.display_name or user.username} doesn't have the permission "
                        f"{permission}.", retry=False)  # fmt: skip
    restrictions.apply(ctx.db, user)
    return user


def ids(value: Any, *, limit: int = MAX_ITEMS, what: str = "items") -> list[uuid.UUID]:
    """Ids from one id, an entity dict (``{id: …}``) or a list of either (duplicates and blanks dropped)."""
    items = value if isinstance(value, list | tuple) else ([] if value in (None, "") else [value])
    out: list[uuid.UUID] = []
    for item in items:
        found = as_uuid(item)
        if found is None:
            raise StepError("config_invalid", f"“{str(item)[:60]}” isn't a valid id.", retry=False)
        if found not in out:
            out.append(found)
    if len(out) > limit:
        raise StepError("config_invalid", f"At most {limit} {what} at once.", retry=False)
    return out


def track(ctx: RunContext, value: Any) -> Track:
    """The track ``value`` names, as the workflow's owner sees it (``not_found`` when missing or hidden)."""
    track_id = as_uuid(value)
    if track_id is None:
        raise StepError("config_invalid", "Choose a track.", retry=False)
    if ctx.entity("track", track_id) is None:
        raise StepError(
            "not_found", "The track doesn't exist, or the workflow's owner can't see it.", retry=False
        )
    found = ctx.db.get(Track, track_id)
    if found is None:  # pragma: no cover - the entity loader just found it
        raise StepError("not_found", "The track doesn't exist.", retry=False)
    return found


def tracks(ctx: RunContext, value: Any, *, limit: int = MAX_ITEMS) -> list[Track]:
    """Several tracks (one id or a list), each as the owner sees it."""
    out = [track(ctx, track_id) for track_id in ids(value, limit=limit, what="tracks")]
    if not out:
        raise StepError("config_invalid", "Choose at least one track.", retry=False)
    return out


def title(ctx: RunContext, value: Any) -> str:
    """A track's title for dry-run sentences (never fails)."""
    found = ctx.entity("track", value)
    return str(found.get("title")) if found else "the track"


def quote(value: Any, limit: int = 80) -> str:
    text = str(value or "").strip()
    return f"“{text[:limit]}{'…' if len(text) > limit else ''}”"


@contextmanager
def service_errors() -> Iterator[None]:
    """Turn the errors Sonara's services raise into step errors with stable codes. Bad input, missing things,
    conflicts and refusals don't retry; unavailable services and rate limits do."""
    try:
        yield
    except StepError:
        raise
    except NotFound as exc:
        raise StepError("not_found", exc.message, retry=False) from exc
    except ValidationFailed as exc:
        raise StepError("config_invalid", exc.message, retry=False) from exc
    except PathNotAllowed as exc:
        raise StepError("path_not_allowed", exc.message, retry=False) from exc
    except Conflict as exc:
        raise StepError("conflict", exc.message, retry=False) from exc
    except Forbidden as exc:
        reason = (exc.details or {}).get("reason")
        raise StepError(str(reason) if reason else "forbidden", exc.message, retry=False) from exc
    except (ServiceUnavailable, RateLimited) as exc:
        raise StepError("unavailable", exc.message, retry=True) from exc
    except SonaraError as exc:
        raise StepError(exc.code, exc.message, retry=False) from exc
