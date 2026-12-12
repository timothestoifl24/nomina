"""A writer for D. J. Bernstein's constant database (CDB) format.

dnsdist reads CDB files natively (``newCDBKVStore``) and re-opens them when
they change, which is what makes very large blocklists cheap: one hash lookup
per query, no Lua table in memory. The format is small enough to write here
rather than depend on a C extension: a 2048-byte header of 256 (offset,
length) pointers, the records, then 256 hash tables of (hash, offset) slots.
"""

from __future__ import annotations

import os
import struct
import tempfile
from collections.abc import Iterable


def cdb_hash(data: bytes) -> int:
    h = 5381
    for byte in data:
        h = ((h << 5) + h) & 0xFFFFFFFF
        h ^= byte
    return h


def write_cdb(path: str, items: Iterable[tuple[bytes, bytes]]) -> int:
    """Write ``items`` to ``path`` atomically; returns the number of records."""
    directory = os.path.dirname(path) or "."
    fd, tmp = tempfile.mkstemp(prefix=".cdb-", dir=directory)
    count = 0
    try:
        with os.fdopen(fd, "wb") as out:
            out.write(b"\0" * 2048)
            position = 2048
            buckets: list[list[tuple[int, int]]] = [[] for _ in range(256)]
            for key, value in items:
                out.write(struct.pack("<II", len(key), len(value)))
                out.write(key)
                out.write(value)
                h = cdb_hash(key)
                buckets[h & 0xFF].append((h, position))
                position += 8 + len(key) + len(value)
                count += 1
            header = []
            for bucket in buckets:
                slots = len(bucket) * 2
                table = [(0, 0)] * slots
                for h, offset in bucket:
                    slot = (h >> 8) % slots
                    while table[slot][1]:
                        slot = (slot + 1) % slots
                    table[slot] = (h, offset)
                header.append((position, slots))
                for h, offset in table:
                    out.write(struct.pack("<II", h, offset))
                    position += 8
            out.seek(0)
            for offset, slots in header:
                out.write(struct.pack("<II", offset, slots))
        os.chmod(tmp, 0o644)
        os.replace(tmp, path)
    except BaseException:
        if os.path.exists(tmp):
            os.unlink(tmp)
        raise
    return count
