"""Top-level genres and the subgenres below them."""

from __future__ import annotations

import uuid
from collections.abc import Iterable

from sqlalchemy.orm import Session

from sonara.services.metadata.genres import GenreIndex


class GenreTree:
    """The library's genres with their parents, read once. ``split`` tells top-level genres and subgenres apart, so a
    ranking of one never holds the other."""

    def __init__(self, db: Session) -> None:
        self.index = GenreIndex.load(db)
        self._roots: dict[uuid.UUID, uuid.UUID] = {}
        self._split: dict[frozenset[uuid.UUID], tuple[list[str], list[str]]] = {}

    def root(self, genre_id: uuid.UUID) -> uuid.UUID:
        """The top-level genre above this one (itself when it is one)."""
        if genre_id not in self._roots:
            top, seen = genre_id, {genre_id}
            while (parent := self.index.parents.get(top)) is not None and parent not in seen:
                seen.add(parent)
                top = parent
            self._roots[genre_id] = top
        return self._roots[genre_id]

    def below(self, genre_id: uuid.UUID) -> set[uuid.UUID]:
        """This genre and every one under it."""
        children: dict[uuid.UUID, list[uuid.UUID]] = {}
        for child, parent in self.index.parents.items():
            if parent is not None:
                children.setdefault(parent, []).append(child)
        found, waiting = {genre_id}, [genre_id]
        while waiting:
            for child in children.get(waiting.pop(), ()):
                if child not in found:
                    found.add(child)
                    waiting.append(child)
        return found

    def split(self, ids: Iterable[uuid.UUID]) -> tuple[list[str], list[str]]:
        """``(top-level genres, subgenres)`` of a recording's genres."""
        found = frozenset(ids)
        if found not in self._split:  # (many recordings have the same)
            self._split[found] = (
                sorted({str(self.root(g)) for g in found}),
                sorted({str(g) for g in found if self.root(g) != g}),
            )
        return self._split[found]
