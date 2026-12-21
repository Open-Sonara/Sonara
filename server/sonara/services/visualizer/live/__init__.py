"""What is live: players that tell what they play, and who follows them: other screens, overlays, programs with a key, lights.

::

    from sonara.services.visualizer import live

    with live.hub.tap(user_id, streams={"levels", "beats"}, hz=10) as tap:
        while await tap.changed(timeout=0.5):
            use(tap.frame)  # the newest, or None

``hub``
    Who is connected and what goes from whom to whom (:mod:`.hub`). One per process; processes meet in Redis.
:func:`recheck`
    After something about a person's rights changed, or a switch: their sockets look again once this is committed.
:func:`is_private`
    Whether a private session runs: what follows somebody for others stops then.
``messages``, ``access``, ``reports``
    What is said over the socket, who may listen, what becomes of the picture (events, numbers).
"""

from __future__ import annotations

import uuid

from sqlalchemy.orm import Session

from sonara.services.settings import VisualizerSettings
from sonara.services.visualizer import config
from sonara.services.visualizer.live import access, messages, reports
from sonara.services.visualizer.live.access import is_private
from sonara.services.visualizer.live.hub import Hub, Palette, Playback, ReceiverInfo, Tap
from sonara.services.visualizer.live.hub import Moment as Frame
from sonara.services.visualizer.live.messages import UNAUTHENTICATED
from sonara.services.visualizer.live.transport import RedisTransport
from sonara.services.visualizer.live.world import Sonara

__all__ = ["UNAUTHENTICATED", "Frame", "Hub", "Palette", "Playback", "ReceiverInfo", "Tap", "access", "gone", "hub",
           "is_private", "messages", "recheck", "reports"]  # fmt: skip

_world = Sonara()
hub = Hub(RedisTransport(), _world)
_world.hub = hub


def recheck(db: Session, user_id: uuid.UUID | None) -> None:
    """Every socket of this person (None: of everybody) looks at its rights again, as soon as this is committed."""
    from sonara.worker import dispatch

    dispatch.after_commit(db, lambda: hub.recheck(user_id))


def gone(user_id: uuid.UUID, device_id: uuid.UUID) -> None:
    """A device isn't connected to Sonara Connect any more (blocking)."""
    reports.left(hub, user_id, device_id)
    hub.reported(user_id)


@config.on_saved
def _switched(db: Session, before: VisualizerSettings, after: VisualizerSettings) -> None:
    names = ("enabled", "displays", "overlays", "external_streams", "max_hz")
    if any(getattr(before, name) != getattr(after, name) for name in names):
        recheck(db, None)
