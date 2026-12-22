"""
The live recorder (`heat3d-xplane record`): asks X-Plane for every dataref it has, keeps every answer in a capture
(capture.py), one capture per flight, and measures what that costs.

Order of a start: RPOS and the watched datarefs (frame time, flight time, pause) -> a 3 s baseline of X-Plane's frame
time -> the tiers one by one (own, ai, then state and slow over UDP or the Web API), 100 RREF requests per 100 ms as
X-Plane's documentation asks. With a tier's rate on "auto" the `Governor` checks the frame time after the tier is
running: more than 5 % (and 0.2 ms) above the baseline steps the tier's rate down one step and checks again, down to
1 Hz. Every decision is a NOTE in the capture and ends up in the file's metadata.

A flight ends when `sim/time/total_flight_time_sec` goes back (a new flight, a crash reset, another aircraft) or X-Plane
goes quiet for `quiet_end_s`; the capture is closed and, with --watch, converted in a separate low-priority process.
X-Plane forgets subscriptions when it restarts: while it is quiet the recorder asks again every 5 s and, when answers
come back without the bulk of the plan, subscribes everything again.

Strictly read-only: the UDP socket only sends RREF/RPOS requests, the Web API client only GETs and subscribes.
"""

from __future__ import annotations

import json
import os
import select
import statistics
import subprocess
import sys
import time
from dataclasses import dataclass, field
from pathlib import Path

import numpy as np

from . import __version__, capture, config, datarefs, plan as plan_mod, protocol, webapi

QUIET_S = 3.0
ASK_AGAIN_S = 5.0
COST_EVERY_S = 10.0
BASELINE_S = 3.0
SETTLE_S = 1.0
MEASURE_S = 3.0
SLOWER = 1.05
SLOWER_ABS = 0.0002
MAX_STEPS = 6
WEB_BATCH = 500


class Clock:
    def __init__(self):
        self.wall0, self.perf0 = time.time(), time.perf_counter()

    def __call__(self) -> float:
        return self.wall0 + (time.perf_counter() - self.perf0)


@dataclass
class Batches:
    """RREF requests waiting to go: at most BATCH per BATCH_GAP_S."""
    items: list = field(default_factory=list)  # (freq, key, name)
    last: float = 0.0

    def add(self, freq: int, elems) -> None:
        self.items += [(freq, k, n) for k, n in elems]

    def pump(self, sock: protocol.ReadOnlySocket, now: float) -> int:
        if not self.items or now - self.last < protocol.BATCH_GAP_S:
            return 0
        go, self.items = self.items[:protocol.BATCH], self.items[protocol.BATCH:]
        for freq, key, name in go:
            sock.send(protocol.rref_request(freq, key, name))
        self.last = now
        return len(go)

    @property
    def empty(self) -> bool:
        return not self.items


class Governor:
    """Brings the tiers in one by one and steps an "auto" tier down while X-Plane's frame time suffers."""

    ORDER = ("own", "ai", "state", "slow")

    def __init__(self, plan: plan_mod.Plan, note):
        self.plan, self.note = plan, note
        self.phase = "baseline"
        self.since = 0.0
        self.tier_i = -1
        self.baseline: float | None = None
        self.frames: list[tuple[float, float]] = []
        self.steps = {t: 0 for t in self.ORDER}
        self.decisions: list[dict] = []
        self.done = False

    def frame(self, t: float, period: float) -> None:
        if 0.0 < period < 2.0:
            self.frames.append((t, period))
            if len(self.frames) > 20000:
                del self.frames[:10000]

    def median_since(self, t0: float) -> float | None:
        v = [p for t, p in self.frames if t >= t0]
        return statistics.median(v) if len(v) >= 5 else None

    def udp_tiers(self) -> list[str]:
        return [t for t in self.ORDER if self.plan.route.get(t) == "udp"]

    def step(self, now: float, batches: Batches) -> list[str]:
        """Advance; returns tiers whose elements must be (re)queued now."""
        if self.done:
            return []
        if self.phase == "baseline":
            if self.since == 0.0:
                self.since = now
            if now - self.since >= BASELINE_S:
                self.baseline = self.median_since(self.since)
                self.note("baseline", frame_period_s=self.baseline)
                return self._next(now)
            return []
        if self.phase == "subscribing":
            if batches.empty:
                self.phase, self.since = "settling", now
            return []
        if self.phase == "settling" and now - self.since >= SETTLE_S:
            self.phase, self.since = "measuring", now
            return []
        if self.phase == "measuring" and now - self.since >= MEASURE_S:
            tier = self.tier
            got = self.median_since(self.since)
            d = {"tier": tier, "hz": self.plan.hz[tier], "auto": self.plan.auto.get(tier, False),
                 "baseline_s": self.baseline, "measured_s": got}
            worse = (got is not None and self.baseline is not None
                     and got > self.baseline * SLOWER + SLOWER_ABS)
            d["slower"] = worse
            if worse and self.plan.auto.get(tier) and self.plan.hz[tier] > 1 and self.steps[tier] < MAX_STEPS:
                self.steps[tier] += 1
                self.plan.hz[tier] = config.step_down(self.plan.hz[tier])
                d["action"] = f"rate down to {self.plan.hz[tier]} Hz"
                self.decisions.append(d)
                self.note("rate", **d)
                self.phase = "subscribing"
                return [tier]
            d["action"] = "kept"
            self.decisions.append(d)
            self.note("rate", **d)
            return self._next(now)
        return []

    @property
    def tier(self) -> str:
        return self.udp_tiers()[self.tier_i]

    def _next(self, now: float) -> list[str]:
        self.tier_i += 1
        tiers = self.udp_tiers()
        if self.tier_i >= len(tiers):
            self.done = True
            self.phase = "running"
            self.note("subscribed", hz=dict(self.plan.hz))
            return []
        self.phase = "subscribing"
        return [tiers[self.tier_i]]


@dataclass
class Cost:
    t0: float
    cpu0: float = field(default_factory=time.process_time)
    packets: int = 0
    bytes: int = 0
    values: int = 0
    web_msgs: int = 0
    web_bytes: int = 0
    handle_us: list = field(default_factory=list)
    last: float = 0.0
    last_cpu: float = 0.0
    last_packets: int = 0
    last_values: int = 0
    last_bytes: int = 0
    samples: list = field(default_factory=list)

    def sample(self, now: float, frames: list[tuple[float, float]]) -> dict:
        cpu = time.process_time()
        dt = max(now - (self.last or self.t0), 1e-6)
        h = sorted(self.handle_us)
        recent = [p for t, p in frames if t >= now - COST_EVERY_S]
        doc = {
            "t": now, "window_s": round(dt, 3),
            "cpu_share": round((cpu - (self.last_cpu or self.cpu0)) / dt, 5),
            "udp_packets_per_s": round((self.packets - self.last_packets) / dt, 2),
            "udp_values_per_s": round((self.values - self.last_values) / dt, 1),
            "udp_bytes_per_s": round((self.bytes - self.last_bytes) / dt, 1),
            "web_messages": self.web_msgs, "web_bytes": self.web_bytes,
            "handle_us_p50": h[len(h) // 2] if h else None, "handle_us_p99": h[int(len(h) * 0.99)] if h else None,
            "handle_us_max": h[-1] if h else None,
            "sim_frame_period_s_median": statistics.median(recent) if recent else None,
        }
        self.last, self.last_cpu = now, cpu
        self.last_packets, self.last_values, self.last_bytes = self.packets, self.values, self.bytes
        self.handle_us = []
        self.samples.append(doc)
        return doc


def _port_file() -> Path:
    return config.folder() / "last_port.json"


def last_port() -> int:
    """The port the last recorder used, if it is an ephemeral one (else 0: let the system choose)."""
    try:
        p = int(json.loads(_port_file().read_text(encoding="utf-8")).get("port", 0))
    except (OSError, ValueError, AttributeError):
        return 0
    return p if p >= protocol.EPHEMERAL_MIN and p not in protocol.FORBIDDEN_PORTS else 0


def remember_port(port: int) -> None:
    try:
        _port_file().parent.mkdir(parents=True, exist_ok=True)
        _port_file().write_text(json.dumps({"port": port}), encoding="utf-8")
    except OSError:
        pass


def self_command() -> list[str]:
    if getattr(sys, "frozen", False):
        return [sys.executable, "heat3d-xplane"]
    return [sys.executable, "-m", "heat3d_ext_xplane"]


def spawn_convert(path: Path, out: Path) -> None:
    """Convert a finished capture in a separate quiet, low-priority process (the recording goes on)."""
    flags = getattr(subprocess, "CREATE_NO_WINDOW", 0) | getattr(subprocess, "BELOW_NORMAL_PRIORITY_CLASS", 0)
    try:
        subprocess.Popen([*self_command(), "convert", str(path), "-o", str(out)], creationflags=flags,
                         stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, stdin=subprocess.DEVNULL)
    except OSError as e:
        print(f"could not start the converter: {e}", flush=True)


class WebSide:
    """The Web API part: dataref list, subscriptions, whole values by GET."""

    def __init__(self, rec: "Recorder"):
        self.rec = rec
        self.api = webapi.ReadOnlyWeb(rec.cfg.get("host", "127.0.0.1"), int(rec.cfg.get("web_port", 8086)))
        self.ws: webapi.WebSocket | None = None
        self.ids: dict[int, str] = {}
        self.latest: dict[str, object] = {}  # id -> last value, for the SNAP at a new file
        self.next_try = 0.0
        self.next_rare = 0.0
        self.snapshot_done = False
        self.available = False
        self.capabilities: dict | None = None
        self.measure_from: float | None = None
        self.getter = None
        self.got: list = []  # (time, document) from the GET thread

    def probe(self) -> bool:
        try:
            self.capabilities = self.api.capabilities()
            self.available = True
        except (OSError, ValueError):
            self.available = False
        return self.available

    def connect(self, now: float) -> None:
        r = self.rec
        self.next_try = now + 5.0
        try:
            if self.capabilities is None:
                self.probe()
            if not self.available:
                return
            refs = self.api.datarefs()
            if not refs:
                return  # no flight loaded yet: X-Plane lists nothing
            r.write_json(capture.HTTP, {"what": "datarefs", "version": self.api.version,
                                        "capabilities": self.capabilities, "data": refs})
            self.ids = {int(d["id"]): d["name"] for d in refs if "id" in d and "name" in d}
            cmds = []
            if r.cfg.get("commands", True):
                try:
                    cmds = self.api.commands()
                    r.write_json(capture.HTTP, {"what": "commands", "data": cmds})
                except (OSError, ValueError):
                    cmds = []
            self.ws = self.api.socket()
            web_tiers = r.plan.web_tiers()
            want = []
            for d in refs:
                name = d.get("name", "")
                i = r.plan.by_name.get(name)
                tier = r.plan.refs[i].tier if i is not None else "plugin"
                if tier in web_tiers or tier == "plugin":
                    want.append(int(d["id"]))
            for k in range(0, len(want), WEB_BATCH):
                self.ws.subscribe_datarefs(want[k:k + WEB_BATCH])
            ids = [int(c["id"]) for c in cmds if "id" in c]
            for k in range(0, len(ids), WEB_BATCH):
                self.ws.subscribe_commands(ids[k:k + WEB_BATCH])
            r.note("web", subscribed_datarefs=len(want), subscribed_commands=len(ids), listed=len(refs),
                   version=self.api.version)
            self.snapshot_done = False
            self.measure_from = now + SETTLE_S
        except (OSError, ValueError) as e:
            r.note("web_error", error=str(e)[:300])
            self.drop()

    def drop(self) -> None:
        if self.ws is not None:
            self.ws.close()
        self.ws = None

    def get_values(self, tiers: set[str]) -> None:
        """Whole values by GET, in a background thread so the UDP stream is never held up; results are written
        by the main loop (`poll`) when they come."""
        import threading

        r = self.rec
        todo = [(ident, name) for ident, name in self.ids.items()
                if (i := r.plan.by_name.get(name)) is not None and r.plan.refs[i].tier in tiers]
        if not todo or (self.getter is not None and self.getter.is_alive()):
            return

        def work():
            for ident, name in todo:
                try:
                    v, err = self.api.value(ident), None
                except (OSError, ValueError) as e:
                    v, err = None, str(e)[:200]
                self.got.append((r.clock(), {"what": "value", "id": ident, "name": name, "data": v,
                                             **({"error": err} if err else {})}))

        self.getter = threading.Thread(target=work, daemon=True)
        self.getter.start()

    def poll(self, now: float) -> None:
        r = self.rec
        while self.got:
            t, doc = self.got.pop(0)
            if r.writer is not None or doc.get("data") is not None:
                r.writer_add(capture.HTTP, json.dumps(doc, separators=(",", ":"), default=str).encode(), t)
        if self.ws is None:
            # after the UDP tiers are in, so the Governor measures each part on its own
            if now >= self.next_try and r.heard_recently(now) and r.governor.done:
                self.connect(now)
            return
        if self.measure_from is not None and now >= self.measure_from + MEASURE_S:
            g = r.governor
            got = g.median_since(self.measure_from)
            slower = got is not None and g.baseline is not None and got > g.baseline * SLOWER + SLOWER_ABS
            d = {"tier": "web (state, slow, plugins)", "hz": 10, "auto": False, "baseline_s": g.baseline,
                 "measured_s": got, "slower": slower,
                 "action": "kept (the Web API has no rate to lower; route 'udp' with lower rates is the choice)"
                 if slower else "kept"}
            g.decisions.append(d)
            r.note("rate", **d)
            self.measure_from = None
        for text in self.ws.receive():
            r.cost.web_msgs += 1
            r.cost.web_bytes += len(text)
            r.writer_add(capture.WEB, text.encode("utf-8"))
            if '"dataref_update_values"' in text[:64]:
                try:
                    self.latest.update(json.loads(text).get("data", {}))
                except ValueError:
                    pass
        if self.ws.closed:
            r.note("web_closed")
            self.drop()
            self.capabilities = None
            return
        if not self.snapshot_done:
            self.snapshot_done = True
            self.get_values({"snapshot", "rare"})
            self.next_rare = now + float(r.cfg.get("rare_every_s", 60))
        elif now >= self.next_rare:
            self.next_rare = now + float(r.cfg.get("rare_every_s", 60))
            self.get_values({"rare"})


class Recorder:
    def __init__(self, cfg: dict, refs: list[datarefs.Dataref], folder: Path, out: Path | None = None,
                 watch: bool = False, web: bool | None = None, log=print, header: dict | None = None):
        self.cfg, self.folder, self.out, self.watch, self.log = cfg, Path(folder), out, watch, log
        self.clock = Clock()
        self.refs = refs
        self.header = header or {}
        # Our own ephemeral port: X-Plane answers to the port a request came from and goes on sending until told
        # to stop. The last run's port is tried first, so a recorder that was killed and started again gets the
        # same stream instead of a second one; never an X-Plane port (protocol.FORBIDDEN_PORTS).
        host, port = cfg.get("host", "127.0.0.1"), int(cfg.get("port", protocol.XPLANE_PORT))
        want = int(cfg.get("listen_port", 0) or 0) or last_port()
        try:
            self.sock = protocol.ReadOnlySocket(host, port, ("127.0.0.1", want))
        except OSError:
            self.sock = protocol.ReadOnlySocket(host, port)
        remember_port(self.sock.port)
        self.websd = WebSide(self) if str(cfg.get("route", "auto")).lower() != "udp" else None
        has_web = self.websd.probe() if (self.websd is not None and web is None) else bool(web)
        self.plan = plan_mod.make(refs, cfg, has_web)
        if not has_web:
            self.websd = None
        self.cost = Cost(self.clock())
        self.batches = Batches()
        self.writer: capture.CaptureWriter | None = None
        self.path: Path | None = None
        self.governor = Governor(self.plan, self.note)
        self.watch_keys = {self.plan.key_of(n): n for n in plan_mod.WATCH if self.plan.key_of(n) is not None}
        self.watch_arr = np.zeros(max(self.plan.n_keys, 1), dtype=bool)
        for k in self.watch_keys:
            self.watch_arr[k] = True
        self.bulk_keys = np.zeros(max(self.plan.n_keys, 1), dtype=bool)
        self.last_heard = 0.0
        self.quiet_since: float | None = None
        self.asked = 0.0
        self.flight_time: float | None = None
        self.resumed_at: float | None = None
        self.bulk_seen = False
        self.next_cost = 0.0
        self.files: list[Path] = []
        self.started = False

    # ------------------------------------------------------------ capture file

    def note(self, what: str, **kv) -> None:
        self.write_json(capture.NOTE, {"what": what, **kv})

    def write_json(self, kind: int, doc) -> None:
        if self.writer is None:
            self.open_file()
        self.writer.add_json(kind, self.clock(), doc)

    def writer_add(self, kind: int, payload: bytes, t: float | None = None) -> None:
        if self.writer is None:
            self.open_file()
        self.writer.add(kind, self.clock() if t is None else t, payload)

    def open_file(self) -> None:
        stamp = time.strftime("%Y%m%d-%H%M%S", time.localtime())
        n = len(self.files) + 1
        self.folder.mkdir(parents=True, exist_ok=True)
        self.path = self.folder / f"xplane-{stamp}-{os.getpid()}-{n}.xpcap"
        (self.path.with_name(self.path.name + ".open")).write_text(str(os.getpid()), encoding="utf-8")
        self.writer = capture.CaptureWriter(self.path)
        self.files.append(self.path)
        now = self.clock()
        self.writer.add_json(capture.PLAN, now, {**self.plan.doc(), "recorder": {
            "name": "heat3d-xplane", "version": __version__, "datarefs_txt": self.header,
            "config": self.cfg, "pid": os.getpid()}})
        if self.websd is not None and self.websd.latest:
            self.writer.add_json(capture.SNAP, now, {"ids": {str(k): v for k, v in self.websd.ids.items()},
                                                     "values": self.websd.latest})
        self.writer.add_json(capture.NOTE, now, {"what": "file_start", "hz": dict(self.plan.hz),
                                                 "route": dict(self.plan.route)})

    def close_file(self, why: str) -> Path | None:
        if self.writer is None:
            return None
        now = self.clock()
        self.writer.add_json(capture.COST, now, self.cost.sample(now, self.governor.frames))
        self.writer.add_json(capture.NOTE, now, {"what": "file_end", "why": why,
                                                 "decisions": self.governor.decisions})
        self.writer.close()
        path = self.path
        try:
            path.with_name(path.name + ".open").unlink()
        except OSError:
            pass
        self.writer, self.path = None, None
        self.log(f"flight saved: {path.name} ({why})")
        if self.watch and self.out is not None:
            spawn_convert(path, self.out)
        return path

    # ------------------------------------------------------------ asking

    def ask_basics(self, now: float) -> None:
        """RPOS and the watched datarefs: cheap, sent again while X-Plane is quiet."""
        self.sock.send(protocol.rpos_request(self.plan.hz["own"]))
        for k, n in self.watch_keys.items():
            self.sock.send(protocol.rref_request(self.plan.hz["own"], k, n))
        self.asked = now

    def queue_tier(self, tier: str) -> None:
        elems = self.plan.udp_elements(tier)
        self.batches.add(self.plan.hz[tier], elems)
        for k, _n in elems:
            if not self.watch_arr[k]:
                self.bulk_keys[k] = True
        if tier == "own":
            self.sock.send(protocol.rpos_request(self.plan.hz["own"]))

    def restart_plan(self, now: float) -> None:
        self.governor = Governor(self.plan, self.note)
        self.batches = Batches()
        self.ask_basics(now)

    def stop_all(self) -> None:
        """Stop (freq 0) exactly what this recorder's socket subscribed, so X-Plane stops sending when it ends."""
        self.sock.stop_all()

    # ------------------------------------------------------------ receiving

    def heard_recently(self, now: float) -> bool:
        return now - self.last_heard < QUIET_S

    def handle(self, packets: list[bytes], now: float) -> None:
        for p in packets:
            h0 = time.perf_counter()
            self.writer_add(capture.UDP, p, now)
            self.cost.packets += 1
            self.cost.bytes += len(p)
            if p[:4] == b"RREF":
                try:
                    pairs = protocol.decode_rref(p)
                except ValueError:
                    continue
                self.cost.values += len(pairs)
                idx = pairs["i"]
                ok = (idx >= 0) & (idx < self.watch_arr.size)
                if not ok.all():
                    pairs, idx = pairs[ok], idx[ok]
                if not self.bulk_seen and self.bulk_keys[idx].any():
                    self.bulk_seen = True
                if self.watch_arr[idx].any():
                    for k, v in zip(idx[self.watch_arr[idx]], pairs["v"][self.watch_arr[idx]]):
                        self.watched(self.watch_keys[int(k)], float(v), now)
            self.cost.handle_us.append(int((time.perf_counter() - h0) * 1e6))
        if packets:
            if self.quiet_since is not None:
                self.note("answers_again", quiet_s=round(now - self.quiet_since, 2))
                self.resumed_at, self.bulk_seen = now, False
            self.quiet_since = None
            self.last_heard = now
            if not self.started:
                self.started = True
                self.log("X-Plane answers: recording")

    def watched(self, name: str, v: float, now: float) -> None:
        if name == "sim/time/framerate_period":
            self.governor.frame(now, v)
        elif name == "sim/time/total_flight_time_sec":
            if self.flight_time is not None and v < self.flight_time - 1.0:
                self.close_file("new flight (flight time went back)")
                self.note("flight_start", flight_time_s=v)
            self.flight_time = v

    # ------------------------------------------------------------ the loop

    def run(self, seconds: float | None = None, stop=None) -> list[Path]:
        self.log(f"asking X-Plane at {self.cfg.get('host')}:{self.cfg.get('port')} "
                 f"(Web API: {'yes' if self.websd else 'no'}); stop with Ctrl+C")
        end = None if seconds is None else time.monotonic() + seconds
        now = self.clock()
        self.ask_basics(now)
        try:
            while end is None or time.monotonic() < end:
                if stop is not None and stop():
                    break
                self.step()
        except KeyboardInterrupt:
            pass
        finally:
            self.finish()
        return self.files

    def step(self, timeout: float = 0.002) -> None:
        socks = [self.sock.fileno()] + ([self.websd.ws.fileno()] if self.websd and self.websd.ws else [])
        try:
            select.select(socks, [], [], timeout)
        except (OSError, ValueError):
            time.sleep(timeout)
        now = self.clock()
        self.handle(self.sock.recv_all(), now)
        if self.heard_recently(now):
            for tier in self.governor.step(now, self.batches):
                self.queue_tier(tier)
            self.batches.pump(self.sock, now)
            if self.resumed_at is not None and now - self.resumed_at > 2.0:
                if not self.bulk_seen and self.governor.done:
                    self.note("resubscribe", why="answers came back without the plan (X-Plane restarted?)")
                    self.restart_plan(now)
                self.resumed_at = None
        else:
            if self.started and self.quiet_since is None:
                self.quiet_since = now
                self.note("quiet")
            if self.quiet_since is not None and now - self.quiet_since > float(self.cfg.get("quiet_end_s", 30)):
                self.close_file("X-Plane went quiet")
                self.flight_time = None
                self.started = False
                self.quiet_since = None
            if now - self.asked > ASK_AGAIN_S:
                self.ask_basics(now)
        if self.websd is not None:
            self.websd.poll(now)
        if self.writer is not None:
            if now >= self.next_cost:
                if self.next_cost:
                    self.writer.add_json(capture.COST, now, self.cost.sample(now, self.governor.frames))
                self.next_cost = now + COST_EVERY_S
            self.writer.tick()

    def finish(self) -> None:
        try:
            self.stop_all()
        except OSError:
            pass
        if self.websd is not None:
            self.websd.drop()
        self.close_file("recorder stopped")
        self.sock.close()
