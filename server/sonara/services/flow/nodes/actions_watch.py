"""Sonara Watch actions (Phase 37, spec §53.39, §53.40; WP fills this module): follow an artist, monitor an artist,
release or composition (WE's ``watch/monitors`` and WS's ``watch/targets``), create a discovery search, refresh a
target, apply a profile, pause or resume monitoring, create a reminder (WN), add a discovery to the wishlist, add a
playable recording to a playlist, request authorized acquisition (the existing acquisition actions), request a quality
evaluation (the existing Quality action), notify, create a review item, generate a monitoring report.

Rules (WX8, WX35): actions run as the workflow's person with the route's permission checks and caps; personal
workflows act only on their owner's follows, targets and reminders; jobs and requests keep the step's origin
(recursion protection); test runs simulate. Parts of Watch not on the server yet make the step fail with
``not_supported`` naming the part.

Nothing is registered until WP builds the actions (an empty module is a valid ``BUILTIN_MODULES`` entry).
"""

from __future__ import annotations
