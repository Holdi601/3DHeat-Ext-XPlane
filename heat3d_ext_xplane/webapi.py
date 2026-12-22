"""
X-Plane's local Web API (X-Plane 12.1.1 and up; developer.x-plane.com "X-Plane Web API"), read side only.

    GET  http://127.0.0.1:8086/api/capabilities            versions, X-Plane's version
    GET  /api/v<n>/datarefs                                 every dataref X-Plane has now, plugins' and aircraft's too:
                                                            {"data": [{"id", "name", "value_type"}]}
    GET  /api/v<n>/datarefs/{id}/value                      one value whole (arrays whole, `data` as base64)
    GET  /api/v<n>/commands                                 every command: {"data": [{"id", "name", "description"}]}
    WS   ws://127.0.0.1:8086/api/v<n>
         dataref_subscribe_values {"datarefs": [{"id"}...]}  -> dataref_update_values {"data": {id: value}} at 10 Hz,
                                                               the first all values, then only the changed ones
         command_subscribe_is_active {"commands": [{"id"}]}  -> command_update_is_active {"data": {id: bool}}

Ids hold for one X-Plane run only. Only GET and these subscribe/unsubscribe messages are ever sent: `ReadOnlyWeb`
refuses anything else (no PATCH/POST, no dataref_set_values, no command_set_is_active). Settings > Network
"Disable Incoming Traffic" makes X-Plane answer 403.

The WebSocket client is a small RFC 6455 client on the standard library (text frames, fragments, ping/pong, close).
"""

from __future__ import annotations

import base64
import http.client
import json
import os
import socket
import struct

ALLOWED_WS = {"dataref_subscribe_values", "dataref_unsubscribe_values", "command_subscribe_is_active",
              "command_unsubscribe_is_active"}


class WriteRefused(RuntimeError):
    pass


def check_message(msg: dict) -> None:
    if msg.get("type") not in ALLOWED_WS:
        raise WriteRefused(f"refused to send {msg.get('type')!r}: the recorder only subscribes to values")


class ReadOnlyWeb:
    def __init__(self, host: str = "127.0.0.1", port: int = 8086, timeout: float = 5.0):
        self.host, self.port, self.timeout = host, port, timeout
        self.version = "v1"

    def get(self, path: str):
        """GET a JSON document; raises OSError / ValueError when X-Plane does not answer with one."""
        c = http.client.HTTPConnection(self.host, self.port, timeout=self.timeout)
        try:
            c.request("GET", path, headers={"Accept": "application/json"})
            r = c.getresponse()
            body = r.read()
            if r.status != 200:
                raise OSError(f"HTTP {r.status} for {path}: {body[:200]!r}")
            return json.loads(body.decode("utf-8"))
        finally:
            c.close()

    def capabilities(self) -> dict:
        doc = self.get("/api/capabilities")
        versions = doc.get("api", {}).get("versions", []) if isinstance(doc, dict) else []
        if versions:
            self.version = sorted(versions, key=lambda v: int(v[1:]) if v[1:].isdigit() else 0)[-1]
        return doc

    def datarefs(self) -> list[dict]:
        return self.get(f"/api/{self.version}/datarefs").get("data", [])

    def commands(self) -> list[dict]:
        return self.get(f"/api/{self.version}/commands").get("data", [])

    def value(self, ident: int):
        return self.get(f"/api/{self.version}/datarefs/{int(ident)}/value").get("data")

    def socket(self) -> "WebSocket":
        return WebSocket(self.host, self.port, f"/api/{self.version}", self.timeout)


def decode_data(v):
    """A `data` dataref's base64 text as bytes (other values as they are)."""
    if isinstance(v, str):
        try:
            return base64.b64decode(v, validate=False)
        except (ValueError, TypeError):
            return v.encode("utf-8", "replace")
    return v


def text_of(b: bytes) -> str:
    return b.split(b"\0", 1)[0].decode("utf-8", "replace")


# ------------------------------------------------------------------ WebSocket (client side, RFC 6455)


def encode_frame(payload: bytes, opcode: int = 1, mask: bytes | None = None) -> bytes:
    """One final client frame (clients mask every frame)."""
    mask = mask if mask is not None else os.urandom(4)
    n = len(payload)
    head = bytes([0x80 | opcode])
    if n < 126:
        head += bytes([0x80 | n])
    elif n < 65536:
        head += bytes([0x80 | 126]) + struct.pack(">H", n)
    else:
        head += bytes([0x80 | 127]) + struct.pack(">Q", n)
    masked = bytes(b ^ mask[i % 4] for i, b in enumerate(payload)) if n < 4096 else _mask_fast(payload, mask)
    return head + mask + masked


def _mask_fast(payload: bytes, mask: bytes) -> bytes:
    import numpy as np

    a = np.frombuffer(payload, dtype=np.uint8)
    m = np.resize(np.frombuffer(mask, dtype=np.uint8), a.size)
    return (a ^ m).tobytes()


class FrameReader:
    """Frames out of a byte stream (server frames are unmasked; a masked one is unmasked anyway)."""

    def __init__(self):
        self.buf = bytearray()
        self.parts: list[bytes] = []
        self.part_op = 0

    def feed(self, data: bytes) -> list[tuple[int, bytes]]:
        """Whole messages as (opcode, payload): 1 text, 2 binary, 8 close, 9 ping, 10 pong."""
        self.buf += data
        out = []
        while True:
            b = self.buf
            if len(b) < 2:
                break
            fin, op = b[0] & 0x80, b[0] & 0x0F
            masked, n = b[1] & 0x80, b[1] & 0x7F
            pos = 2
            if n == 126:
                if len(b) < 4:
                    break
                n = struct.unpack_from(">H", b, 2)[0]
                pos = 4
            elif n == 127:
                if len(b) < 10:
                    break
                n = struct.unpack_from(">Q", b, 2)[0]
                pos = 10
            mask = b""
            if masked:
                if len(b) < pos + 4:
                    break
                mask = bytes(b[pos:pos + 4])
                pos += 4
            if len(b) < pos + n:
                break
            payload = bytes(b[pos:pos + n])
            del self.buf[:pos + n]
            if mask:
                payload = _mask_fast(payload, mask)
            if op in (8, 9, 10):
                out.append((op, payload))
                continue
            if op != 0:
                self.part_op, self.parts = op, []
            self.parts.append(payload)
            if fin:
                out.append((self.part_op, b"".join(self.parts)))
                self.parts = []
        return out


class WebSocket:
    def __init__(self, host: str, port: int, path: str, timeout: float = 5.0):
        self.sock = socket.create_connection((host, port), timeout=timeout)
        key = base64.b64encode(os.urandom(16)).decode()
        req = (f"GET {path} HTTP/1.1\r\nHost: {host}:{port}\r\nUpgrade: websocket\r\nConnection: Upgrade\r\n"
               f"Sec-WebSocket-Key: {key}\r\nSec-WebSocket-Version: 13\r\n\r\n")
        self.sock.sendall(req.encode())
        head = b""
        while b"\r\n\r\n" not in head:
            chunk = self.sock.recv(4096)
            if not chunk:
                raise OSError("connection closed during the WebSocket handshake")
            head += chunk
        status, _, rest = head.partition(b"\r\n\r\n")
        first = status.split(b"\r\n", 1)[0]
        if b" 101" not in first:
            raise OSError(f"WebSocket refused: {first!r}")
        self.reader = FrameReader()
        self.pending = self.reader.feed(rest)
        self.sock.setblocking(False)
        self.req_id = 0
        self.closed = False

    def send(self, msg: dict) -> int:
        check_message(msg)
        self.req_id += 1
        msg = dict(msg, req_id=self.req_id)
        data = encode_frame(json.dumps(msg, separators=(",", ":")).encode())
        self.sock.setblocking(True)
        try:
            self.sock.sendall(data)
        finally:
            self.sock.setblocking(False)
        return self.req_id

    def subscribe_datarefs(self, ids: list[int]) -> int:
        return self.send({"type": "dataref_subscribe_values", "params": {"datarefs": [{"id": int(i)} for i in ids]}})

    def subscribe_commands(self, ids: list[int]) -> int:
        return self.send({"type": "command_subscribe_is_active", "params": {"commands": [{"id": int(i)} for i in ids]}})

    def receive(self) -> list[str]:
        """Text messages waiting (never blocks). Answers pings; marks `closed` when the server goes."""
        msgs = []
        frames, self.pending = self.pending, []
        while True:
            try:
                data = self.sock.recv(1 << 20)
            except (BlockingIOError, socket.timeout):
                break
            except OSError:
                self.closed = True
                break
            if not data:
                self.closed = True
                break
            frames += self.reader.feed(data)
        for op, payload in frames:
            if op == 1:
                msgs.append(payload.decode("utf-8", "replace"))
            elif op == 9:
                try:
                    self.sock.setblocking(True)
                    self.sock.sendall(encode_frame(payload, opcode=10))
                    self.sock.setblocking(False)
                except OSError:
                    self.closed = True
            elif op == 8:
                self.closed = True
        return msgs

    def fileno(self) -> int:
        return self.sock.fileno()

    def close(self) -> None:
        try:
            self.sock.setblocking(True)
            self.sock.sendall(encode_frame(b"", opcode=8))
        except OSError:
            pass
        try:
            self.sock.close()
        except OSError:
            pass
        self.closed = True
