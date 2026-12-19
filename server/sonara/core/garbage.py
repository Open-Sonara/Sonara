"""Python's search for garbage in processes that run for months."""

from __future__ import annotations

import gc

from sqlalchemy.orm import configure_mappers

__all__ = ["settle"]

_settled = False


def settle() -> None:
    """What a process has loaded by the time it starts stays until it ends: the models, the routes, the libraries, close to a
    million objects. Python went through all of them again whenever a request had made many small ones, which was a quarter
    of the time of a page that counts thousands of recordings. From now on it only goes through what came later. Once per
    process: what there is after the start isn't there for good."""
    global _settled
    if _settled:
        return
    _settled = True
    configure_mappers()  # else the first query does it, after this
    gc.collect()
    gc.freeze()
