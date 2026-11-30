"""A seekable, read-only file object over ranged reads, so mutagen (and anything else that wants a file) can read a
remote object while downloading only the parts it touches.

Reads are rounded to blocks (64 KiB by default) kept in a small LRU cache; a miss fetches the missing run of
blocks in one request plus ``read_ahead`` blocks after it when reading sequentially. ``bytes_downloaded`` and
``requests`` say what it cost, which the tests use to prove tags are read from a few blocks of a large file.
"""

from __future__ import annotations

import io
from collections import OrderedDict
from typing import Any

from sonara.services.storage.base import StorageAdapter

DEFAULT_BLOCK = 64 * 1024


class RangeReader(io.RawIOBase):
    def __init__(
        self,
        adapter: StorageAdapter,
        key: str,
        *,
        size: int | None = None,
        block_size: int = DEFAULT_BLOCK,
        cache_blocks: int = 64,
        read_ahead: int = 1,
    ) -> None:
        super().__init__()
        self.adapter = adapter
        self.key = key
        self.name = key  # mutagen looks at the name's extension when guessing the format
        self.size = adapter.head(key).size if size is None else size
        self.block_size = max(4096, block_size)
        self.cache_blocks = max(2, cache_blocks)
        self.read_ahead = max(0, read_ahead)
        self.bytes_downloaded = 0
        self.requests = 0
        self._pos = 0
        self._blocks: OrderedDict[int, bytes] = OrderedDict()
        self._last_block = -2

    # --- io.RawIOBase -----------------------------------------------------------------------------------------

    def readable(self) -> bool:
        return True

    def seekable(self) -> bool:
        return True

    def tell(self) -> int:
        return self._pos

    def seek(self, offset: int, whence: int = io.SEEK_SET) -> int:
        if whence == io.SEEK_SET:
            target = offset
        elif whence == io.SEEK_CUR:
            target = self._pos + offset
        elif whence == io.SEEK_END:
            target = self.size + offset
        else:
            raise ValueError(f"invalid whence {whence}")
        if target < 0:
            raise OSError("negative seek position")
        self._pos = target
        return self._pos

    def readinto(self, buffer: Any) -> int:
        view = memoryview(buffer).cast("B")
        data = self.read(len(view))
        view[: len(data)] = data
        return len(data)

    def read(self, size: int | None = -1) -> bytes:
        if self.closed:
            raise ValueError("I/O operation on closed file")
        if self._pos >= self.size:
            return b""
        end = self.size if size is None or size < 0 else min(self.size, self._pos + size)
        if end <= self._pos:
            return b""
        first, last = self._pos // self.block_size, (end - 1) // self.block_size
        if last - first + 1 > self.cache_blocks // 2:  # a big read: fetch it directly, don't churn the cache
            data = self.adapter.read_range(self.key, self._pos, end - 1)
            self.requests += 1
            self.bytes_downloaded += len(data)
            self._pos += len(data)
            return data
        self._ensure(first, last)
        out = bytearray()
        for index in range(first, last + 1):
            block = self._blocks[index]
            self._blocks.move_to_end(index)
            start = self._pos - index * self.block_size if index == first else 0
            stop = end - index * self.block_size if index == last else len(block)
            out += block[start:stop]
        self._pos = end
        return bytes(out)

    def readall(self) -> bytes:
        return self.read(-1)

    # --- blocks -----------------------------------------------------------------------------------------------

    def _ensure(self, first: int, last: int) -> None:
        missing = [i for i in range(first, last + 1) if i not in self._blocks]
        if not missing:
            self._last_block = last
            return
        start_block, end_block = missing[0], missing[-1]
        if self.read_ahead and start_block == self._last_block + 1:  # sequential: fetch a little more
            end_block += self.read_ahead
        max_block = (self.size - 1) // self.block_size
        end_block = min(end_block, max_block)
        start = start_block * self.block_size
        end = min(self.size, (end_block + 1) * self.block_size) - 1
        data = self.adapter.read_range(self.key, start, end)
        self.requests += 1
        self.bytes_downloaded += len(data)
        for index in range(start_block, end_block + 1):
            offset = (index - start_block) * self.block_size
            chunk = data[offset : offset + self.block_size]
            if chunk:
                self._blocks[index] = chunk
                self._blocks.move_to_end(index)
        while len(self._blocks) > self.cache_blocks:
            self._blocks.popitem(last=False)
        for index in range(
            first, last + 1
        ):  # a short read (the object shrank): pad so callers see EOF, not KeyError
            self._blocks.setdefault(index, b"")
        self._last_block = last
