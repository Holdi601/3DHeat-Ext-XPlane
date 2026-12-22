"""
The recording plan: which dataref element goes by which route at which rate, written whole into every capture so a
converter needs nothing but the capture.

Keys: every element of every dataref of DataRefs.txt gets a key, in file order (a scalar one, an array one per flat
element, a byte[] of unknown length `UNKNOWN_BYTES`). The key is also the RREF index X-Plane answers with. Datarefs
only the Web API lists (plugins', the aircraft's own) get keys when the converter meets them.

Routes per tier: `own` and `ai` always UDP RREF (fast, every element); `state` and `slow` the Web API when it answers
and the tier's rate is at most its 10 Hz (route "auto"), else UDP; `snapshot` (airfoil tables) read whole once a flight
and `rare` (datarefs X-Plane marks slow to read) read whole every `rare_every_s`, both by Web API GET only.
"""

from __future__ import annotations

from dataclasses import dataclass, field

from . import config
from .datarefs import UNKNOWN_BYTES, Dataref

PLAN_VERSION = 1
#: The datarefs the recorder itself watches while it records (flight resets, frame time, pause).
WATCH = ("sim/time/total_flight_time_sec", "sim/time/framerate_period", "sim/time/paused",
         "sim/time/gpu_time_per_frame_sec_approx", "sim/flightmodel2/misc/has_crashed")


@dataclass
class Plan:
    refs: list[Dataref]
    hz: dict[str, int]
    auto: dict[str, bool]
    route: dict[str, str]  # tier -> "udp" | "web" | "get"
    first_key: list[int] = field(default_factory=list)  # per dataref
    n_keys: int = 0

    def __post_init__(self):
        k = 0
        self.first_key = []
        for d in self.refs:
            self.first_key.append(k)
            k += d.length
        self.n_keys = k
        self.by_name = {d.name: i for i, d in enumerate(self.refs)}

    def udp_elements(self, tier: str) -> list[tuple[int, str]]:
        """(key, "name[i]") of every element this tier sends over UDP."""
        out = []
        for d, k0 in zip(self.refs, self.first_key):
            if d.tier in ("snapshot", "rare"):
                continue
            names = d.elements()
            for i, n in enumerate(names):
                t = d.tier_at(i) if d.dims else d.tier
                if t == tier and self.route.get(t) == "udp":
                    out.append((k0 + i, n))
        return out

    def key_of(self, name: str, index: int | None = None) -> int | None:
        i = self.by_name.get(name)
        if i is None:
            return None
        return self.first_key[i] + (index or 0)

    def web_tiers(self) -> set[str]:
        return {t for t, r in self.route.items() if r == "web"}

    def doc(self) -> dict:
        return {
            "format": "heat3d-xplane-plan", "version": PLAN_VERSION,
            "hz": self.hz, "auto": self.auto, "route": self.route,
            "unknown_bytes": UNKNOWN_BYTES,
            "datarefs": [[d.name, d.base, list(d.dims), d.units, d.tier, d.split, int(d.writable), d.desc,
                          int(d.replaced)] for d in self.refs],
        }


def from_doc(doc: dict) -> Plan:
    refs = []
    for row in doc.get("datarefs", []):
        name, base, dims, units, tier, split, writable, desc = row[:8]
        refs.append(Dataref(name=name, base=base, dims=tuple(dims), writable=bool(writable), units=units, desc=desc,
                            replaced=bool(row[8]) if len(row) > 8 else False, tier=tier, split=split))
    return Plan(refs, dict(doc.get("hz", {})), dict(doc.get("auto", {})), dict(doc.get("route", {})))


def make(refs: list[Dataref], cfg: dict, web: bool) -> Plan:
    hz, auto = {}, {}
    for t in ("own", "ai", "state", "slow"):
        hz[t], auto[t] = config.rate_of(cfg, t)
    route_cfg = str(cfg.get("route", "auto")).lower()
    route = {"own": "udp", "ai": "udp"}
    for t in ("state", "slow"):
        if route_cfg == "udp" or not web:
            route[t] = "udp"
        elif route_cfg == "web":
            route[t] = "web"
        else:
            route[t] = "web" if hz[t] <= config.WEB_HZ else "udp"
        if route[t] == "web":
            hz[t] = config.WEB_HZ  # the Web API's own rate: every change, at most 10 a second
    route["snapshot"] = "get" if web else "none"
    route["rare"] = "get" if web else "none"
    return Plan(refs, hz, auto, route)
