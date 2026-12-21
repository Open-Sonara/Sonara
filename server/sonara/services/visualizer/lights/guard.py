"""At most three noticeable changes a second, whatever the music, the person or a preset ask for (WCAG 2.2, 2.3.1; decisions §11).
The visualizer's own flash guard only sees pictures, so lamps have this one.

**What counts.** A lamp's luminance (0 to 1 of what it can do) going up or down by a tenth or more, against the direction it went
before; and the same for saturated red, which is dangerous at less (WCAG's "red flash"). One long fade is one change, however far it
goes. So in any second at most three changes begin, and a fade that began earlier may still be under way: four at the very most.
WCAG counts pairs of changes and allows three pairs a second, which is six.

**A room, not a lamp.** Lamps that take turns flash the room as much as one that blinks alone. So the three changes are for the whole
session: changes that begin within a tenth of a second count as one moment, there are at most three moments in any second, and
a lamp turns at most once in each.

**What happens beyond that.** The zone stays where it is, or moves only as far as nobody notices, until a moment is free again. Nothing
is made up for later.

Sending less often than this looks (every device has its own pace) can only leave changes out, never add any.
"""

from __future__ import annotations

from collections import deque
from dataclasses import dataclass, field

from sonara.services.visualizer.lights.adapters.base import Shade
from sonara.services.visualizer.lights.color import RGB, blend, luminance, soften_red

__all__ = ["MAX_CHANGES", "NOTICEABLE", "FlashGuard"]

MAX_CHANGES = 3
MOMENT_S = 0.1
# A second, and what a change can be late: within its moment, and until the next command to a fast device
WINDOW_S = 1.0 + MOMENT_S + 0.07
NOTICEABLE = 0.1  # of relative luminance
NOTICEABLE_RED = 0.2  # of how much red there is beyond green and blue
EPSILON = 1e-9


@dataclass(slots=True)
class _Course:
    """Where one number goes: up, down, and the furthest it has been since it last turned. Before its first noticeable change
    it has no direction yet, only the range it has been in."""

    size: float
    direction: int = 0
    low: float | None = None
    high: float = 0.0

    def _next(self, value: float) -> int:
        """The direction a noticeable change to ``value`` would have, 0 when it wouldn't be one."""
        if self.low is None:
            return 0
        if self.direction <= 0 and value - self.low >= self.size - EPSILON:
            return 1
        if self.direction >= 0 and self.high - value >= self.size - EPSILON:
            return -1
        return 0

    def turns(self, value: float) -> bool:
        return self._next(value) != 0

    def go(self, value: float) -> int:
        """Returns the direction it turned to, 0 when it didn't."""
        turn = self._next(value)
        if self.low is None or turn:
            self.direction = turn
            self.low = self.high = value
        else:
            self.low, self.high = min(self.low, value), max(self.high, value)
        return turn

    def join(self, direction: int, value: float) -> None:
        """Another number of the same lamp just turned to ``direction``. If this one is on its way there too, it's the same change
        and doesn't count again when it gets as far."""
        if self.low is None or self.direction == direction:
            return
        moved = value - self.low if direction > 0 else self.high - value
        if moved > self.size / 10:
            self.direction = direction
            self.low = self.high = value


def _values(color: RGB, level: float) -> tuple[float, float, float]:
    """(luminance, how strong its strongest channel is, how red). WCAG's luminance gives blue 7 %, but a blue lamp that goes on and
    off is plain to see in a dark room: so the strongest channel counts too, as 40 % of white. Both are watched on their own; one
    number made of them would hide changes of the other."""
    r, g, b = color
    red = max(0.0, r - g - b) * level * level if r > 0 and r / (r + g + b) >= 0.75 else 0.0
    return luminance(color, level), 0.4 * max(color) * level * level, red


@dataclass(slots=True)
class _Spot:
    courses: tuple[_Course, ...] = field(
        default_factory=lambda: (_Course(NOTICEABLE), _Course(NOTICEABLE), _Course(NOTICEABLE_RED))
    )
    moment: int = 0  # the one it turned in last

    def turns(self, color: RGB, level: float) -> bool:
        return any(c.turns(v) for c, v in zip(self.courses, _values(color, level), strict=True))

    def go(self, color: RGB, level: float) -> None:
        values = _values(color, level)
        turned = {course.go(value) for course, value in zip(self.courses, values, strict=True)} - {0}
        for direction in turned:
            for course, value in zip(self.courses, values, strict=True):
                course.join(direction, value)


class FlashGuard:
    """One per session. ``limit`` changes what a zone is about to show into what it may show."""

    def __init__(self) -> None:
        self._moments: deque[float] = deque()
        self._number = 0  # of the newest moment
        self._spots: dict[str, list[_Spot]] = {}
        self._shown: dict[str, Shade] = {}
        self.held = 0  # how often something was held back (for the status)

    def limit(self, zone: str, wanted: Shade, now: float) -> Shade:
        while self._moments and now - self._moments[0] >= WINDOW_S:
            self._moments.popleft()
        wanted = Shade(tuple(soften_red(c) for c in wanted.colors), min(1.0, max(0.0, wanted.level)))
        before = self._shown.get(zone)
        spots = self._spots.setdefault(zone, [])
        if before is None or len(before.colors) != len(wanted.colors) or len(spots) != len(wanted.colors):
            before = _resized(before, len(wanted.colors)) if before is not None else None
            self._spots[zone] = spots = [_Spot() for _ in wanted.colors]
            if before is not None:
                self._go(spots, before)
        shade = wanted
        if before is None:
            # the lamps come on, or change from what they showed before: that is a change too
            if not self._may_turn(spots, now):
                return Shade(wanted.colors, 0.0)
        elif (turning := self._turning(spots, wanted)) and not self._may_turn(turning, now):
            self.held += 1
            shade = before
            for part in (0.5, 0.25, 0.1):
                nearer = Shade(tuple(blend(a, b, part) for a, b in zip(before.colors, wanted.colors, strict=True)),
                               before.level + (wanted.level - before.level) * part)  # fmt: skip
                if not self._turning(spots, nearer):
                    shade = nearer
                    break
        self._go(spots, shade)
        self._shown[zone] = shade
        return shade

    def _may_turn(self, turning: list[_Spot], now: float) -> bool:
        """Whether these may change noticeably now; if so, they do."""
        if not (self._moments and 0 <= now - self._moments[-1] < MOMENT_S):
            if len(self._moments) >= MAX_CHANGES:
                return False
            self._moments.append(now)
            self._number += 1
        elif any(spot.moment == self._number for spot in turning):
            return False
        for spot in turning:
            spot.moment = self._number
        return True

    @staticmethod
    def _turning(spots: list[_Spot], shade: Shade) -> list[_Spot]:
        return [s for s, color in zip(spots, shade.colors, strict=True) if s.turns(color, shade.level)]

    @staticmethod
    def _go(spots: list[_Spot], shade: Shade) -> None:
        for spot, color in zip(spots, shade.colors, strict=True):
            spot.go(color, shade.level)


def _resized(shade: Shade, count: int) -> Shade:
    old = shade.colors
    return Shade(tuple(old[min(len(old) - 1, i * len(old) // count)] for i in range(count)), shade.level)
