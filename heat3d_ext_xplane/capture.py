"""
The raw capture: everything the recorder received or noted, in arrival order, written as it comes (`.xpcap`).

    file   = b"XPCAP1\\n" chunk*
    chunk  = b"XPCK" u32 raw_len u32 zstd_len u32 crc32(zstd bytes) zstd(record*)
    record = u8 kind  f64 unix_time  u32 len  payload

Kinds: UDP (an X-Plane datagram, whole), WEB (a Web API message, text), PLAN (the subscription plan, JSON), NOTE
(the recorder's own events: started, rates changed, flight ended ... JSON), COST (the recorder's measured cost, JSON),
SNAP (the latest values of the datarefs the Web API sends only on change, JSON, at the start of every file),
HTTP (a Web API document fetched with GET: dataref list, whole values, JSON).

A chunk is closed at least every second, so a crash or a killed recorder loses under a second; a torn last chunk is
skipped on reading.
"""

from __future__ import annotations

import json
import struct
import time
import zlib
from pathlib import Path
from typing import Iterator

MAGIC = b"XPCAP1\n"
CHUNK = b"XPCK"
UDP, WEB, PLAN, NOTE, COST, SNAP, HTTP = 1, 2, 3, 4, 5, 6, 7
KIND_NAMES = {UDP: "udp", WEB: "web", PLAN: "plan", NOTE: "note", COST: "cost", SNAP: "snap", HTTP: "http"}
_REC = struct.Struct("<BdI")
_HEAD = struct.Struct("<4sIII")


def _zstd(data: bytes) -> bytes:
    import pyarrow as pa

    return pa.compress(data, codec="zstd", asbytes=True)


def _unzstd(data: bytes, size: int) -> bytes:
    import pyarrow as pa

    return pa.decompress(data, decompressed_size=size, codec="zstd", asbytes=True)


class CaptureWriter:
    def __init__(self, path: Path, flush_s: float = 1.0, flush_bytes: int = 4 << 20):
        self.path = Path(path)
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self.f = self.path.open("ab")
        if self.f.tell() == 0:
            self.f.write(MAGIC)
            self.f.flush()
        self.buf = bytearray()
        self.flush_s, self.flush_bytes = flush_s, flush_bytes
        self.last_flush = time.monotonic()
        self.records = 0
        self.raw_bytes = 0
        self.closed = False

    def add(self, kind: int, t: float, payload: bytes) -> None:
        self.buf += _REC.pack(kind, t, len(payload))
        self.buf += payload
        self.records += 1
        self.raw_bytes += len(payload)
        if len(self.buf) >= self.flush_bytes:
            self.flush()

    def add_json(self, kind: int, t: float, doc) -> None:
        self.add(kind, t, json.dumps(doc, separators=(",", ":"), default=str).encode("utf-8"))

    def tick(self) -> None:
        if self.buf and time.monotonic() - self.last_flush >= self.flush_s:
            self.flush()

    def flush(self) -> None:
        self.last_flush = time.monotonic()
        if not self.buf:
            return
        raw = bytes(self.buf)
        self.buf = bytearray()
        z = _zstd(raw)
        self.f.write(_HEAD.pack(CHUNK, len(raw), len(z), zlib.crc32(z)) + z)
        self.f.flush()

    def close(self) -> None:
        if self.closed:
            return
        self.flush()
        self.f.close()
        self.closed = True


def read(path: Path) -> Iterator[tuple[int, float, bytes]]:
    """Every record as (kind, unix time, payload); stops quietly at a torn or damaged chunk."""
    with Path(path).open("rb") as f:
        if f.read(len(MAGIC)) != MAGIC:
            raise ValueError(f"{path}: not an X-Plane capture")
        while True:
            head = f.read(_HEAD.size)
            if len(head) < _HEAD.size:
                return
            magic, raw_len, z_len, crc = _HEAD.unpack(head)
            if magic != CHUNK:
                return
            z = f.read(z_len)
            if len(z) < z_len or zlib.crc32(z) != crc:
                return
            raw = _unzstd(z, raw_len)
            pos = 0
            while pos + _REC.size <= len(raw):
                kind, t, n = _REC.unpack_from(raw, pos)
                pos += _REC.size
                yield kind, t, raw[pos:pos + n]
                pos += n


def first_records(path: Path, kinds=(PLAN,), limit: int = 1) -> list[tuple[int, float, bytes]]:
    out = []
    for k, t, p in read(path):
        if k in kinds:
            out.append((k, t, p))
            if len(out) >= limit:
                break
    return out


def span(path: Path) -> tuple[float, float] | None:
    """(first, last) record time."""
    first = last = None
    for _k, t, _p in read(path):
        if first is None:
            first = t
        last = t
    return None if first is None else (first, last)
