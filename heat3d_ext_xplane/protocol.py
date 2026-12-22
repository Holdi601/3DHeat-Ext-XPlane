"""
X-Plane's UDP interface, read side only ("Exchanging Data with X-Plane", shipped in `<X-Plane>/Instructions/`).

The recorder sends exactly two kinds of datagram to port 49000, both requests to be sent data:

    RREF  "RREF\\0" + int32 freq + int32 index + char[400] dataref ("name" or "name[i]"); freq 0 stops it.
          Answer: "RREF" + 1 byte + (int32 index, float32 value) pairs, at most 183 a datagram.
    RPOS  "RPOS\\0" + the rate as NUL-terminated text. Answer: "RPOS" + 1 byte + double lon, lat, elevation (m MSL),
          float AGL (m), pitch, true heading, roll (deg), vx east, vy up, vz south (m/s), P, Q, R (rad/s).

Nothing else is ever built: `ReadOnlySocket.send` refuses any datagram that is not one of these two (no DREF, CMND,
DATA, DSEL, USEL, ISE4, ISE6, VEHX, FAIL ...), so X-Plane's Data Output screen and its output addresses are never
touched and other users of the interface (Tacview's X-Plane plugin, apps listening to X-Plane's data output) keep
working. The recorder binds its own ephemeral port on localhost - never 49000-49010, 49707 or 8086 - and X-Plane
answers RREF/RPOS to that socket only. A stop (RREF with freq 0) only goes for indices this socket subscribed. X-Plane's documented limit: about 148 requests per frame, so they go in batches of 100 with
100 ms between (`BATCH`, `BATCH_GAP_S`).
"""

from __future__ import annotations

import socket
import struct

import numpy as np

XPLANE_PORT = 49000
BATCH = 100
BATCH_GAP_S = 0.1
MAX_PAIRS = 183
ALLOWED = (b"RREF\0", b"RPOS\0")
#: Ports X-Plane and the tools around it use (X-Plane in/out 49000-49010 incl. RakNet, beacon 49707, Web API 8086):
#: never bound by the recorder.
FORBIDDEN_PORTS = frozenset(range(49000, 49011)) | {49707, 8086}
#: The system's ephemeral range (Windows and Linux defaults overlap from here up).
EPHEMERAL_MIN = 49152

RPOS_FORMAT = "<dddffffffffff"
RPOS_SIZE = struct.calcsize(RPOS_FORMAT)
RPOS_FIELDS = ("lon", "lat", "ele", "agl", "pitch", "heading", "roll", "vx", "vy", "vz", "p", "q", "r")
PAIR = np.dtype([("i", "<i4"), ("v", "<f4")])


class WriteRefused(RuntimeError):
    """A datagram that would change something in X-Plane: never sent."""


def rref_request(freq: int, index: int, path: str) -> bytes:
    raw = path.encode("ascii", "replace")[:399]
    return b"RREF\0" + struct.pack("<ii", int(freq), int(index)) + raw.ljust(400, b"\0")


def rpos_request(hz: int) -> bytes:
    return b"RPOS\0" + str(int(hz)).encode("ascii") + b"\0"


def check_read_only(datagram: bytes) -> None:
    if not datagram.startswith(ALLOWED):
        raise WriteRefused(f"refused to send {datagram[:4]!r}: the recorder only asks X-Plane for data")
    if datagram.startswith(b"RREF\0") and len(datagram) != 413:
        raise WriteRefused("malformed RREF request")


def decode_rref(packet: bytes) -> np.ndarray:
    """(index, value) pairs of an RREF answer as a structured array. ValueError on anything else."""
    if packet[:4] != b"RREF" or len(packet) < 5 or (len(packet) - 5) % 8:
        raise ValueError("not an RREF answer")
    return np.frombuffer(packet, dtype=PAIR, offset=5)


def decode_rpos(packet: bytes) -> dict[str, float]:
    if packet[:4] != b"RPOS" or len(packet) < 5 + RPOS_SIZE:
        raise ValueError("not an RPOS answer")
    return dict(zip(RPOS_FIELDS, struct.unpack_from(RPOS_FORMAT, packet, 5)))


def encode_rref_answer(pairs) -> list[bytes]:
    """What X-Plane sends for these (index, value) pairs: for tests and the fake sim."""
    out, pairs = [], list(pairs)
    for k in range(0, len(pairs), MAX_PAIRS):
        body = b"".join(struct.pack("<if", i, v) for i, v in pairs[k:k + MAX_PAIRS])
        out.append(b"RREF," + body)
    return out


def encode_rpos_answer(**v) -> bytes:
    return b"RPOS4" + struct.pack(RPOS_FORMAT, *(float(v.get(k, 0.0)) for k in RPOS_FIELDS))


class ReadOnlySocket:
    """A UDP socket on localhost that can only ask X-Plane for data."""

    def __init__(self, host: str = "127.0.0.1", port: int = XPLANE_PORT, bind: tuple[str, int] = ("127.0.0.1", 0)):
        self.target = (host, port)
        self.sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        if hasattr(socket, "SIO_UDP_CONNRESET"):  # Windows: "nobody listening" must not break the next receive
            try:
                self.sock.ioctl(socket.SIO_UDP_CONNRESET, False)  # type: ignore[attr-defined]
            except OSError:
                pass
        try:
            self.sock.setsockopt(socket.SOL_SOCKET, socket.SO_RCVBUF, 16 << 20)
        except OSError:
            pass
        if bind[1] and (bind[1] in FORBIDDEN_PORTS or bind[1] < EPHEMERAL_MIN):
            bind = (bind[0], 0)
        self.sock.bind(bind)
        self.port = self.sock.getsockname()[1]
        if self.port in FORBIDDEN_PORTS:  # the system never hands these out; refuse to go on if it did
            self.sock.close()
            raise OSError(f"refused to use port {self.port}: X-Plane or another tool needs it")
        self.sock.setblocking(False)
        self.sent = 0
        #: index -> dataref of every RREF this socket asked for and did not stop yet
        self.subscribed: dict[int, str] = {}
        self.rpos_on = False

    def send(self, datagram: bytes) -> None:
        check_read_only(datagram)
        if datagram.startswith(b"RREF\0"):
            freq, index = struct.unpack_from("<ii", datagram, 5)
            if freq == 0:
                if index not in self.subscribed:
                    return  # never stop what this socket did not ask for
                self.subscribed.pop(index)
            else:
                self.subscribed[index] = datagram[13:].split(b"\0", 1)[0].decode("ascii", "replace")
        else:
            on = datagram[5:].split(b"\0", 1)[0] not in (b"0", b"")
            if not on and not self.rpos_on:
                return
            self.rpos_on = on
        try:
            self.sock.sendto(datagram, self.target)
            self.sent += 1
        except OSError:
            pass

    def stop_all(self, pause_every: int = BATCH, pause_s: float = 0.05) -> int:
        """Stop (freq 0) exactly the subscriptions this socket made, and its RPOS; returns how many."""
        n = 0
        for index, name in list(self.subscribed.items()):
            self.send(rref_request(0, index, name))
            n += 1
            if pause_every and n % pause_every == 0:
                import time

                time.sleep(pause_s)
        if self.rpos_on:
            self.send(rpos_request(0))
        return n

    def recv_all(self, limit: int = 20000) -> list[bytes]:
        out: list[bytes] = []
        while len(out) < limit:
            try:
                data, _ = self.sock.recvfrom(65535)
            except (BlockingIOError, socket.timeout):
                break
            except ConnectionResetError:
                continue
            except OSError:
                break
            out.append(data)
        return out

    def fileno(self) -> int:
        return self.sock.fileno()

    def close(self) -> None:
        try:
            self.sock.close()
        except OSError:
            pass
