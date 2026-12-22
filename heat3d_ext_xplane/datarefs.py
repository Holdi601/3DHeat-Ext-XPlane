"""
X-Plane's own list of datarefs (`<X-Plane>/Resources/plugins/DataRefs.txt`), read on the user's machine at run time,
and the recording plan made from it: every readable dataref, every array element, each put into a rate tier.

DataRefs.txt: a header line (`2 1210 <date>`), then one dataref a line, tab separated:

    name  type  writable(y/n)  units  description  [REPLACED/notes]

`type` is `int`, `float`, `double`, `byte` with array sizes (`float[64]`, `float[56][10][4]`, `byte[512]`, `byte[]` =
length not given). A name may carry its element already (`sim/weather/cloud_type[0]`). Writable or not, every dataref
is readable; nothing here writes.

Tiers (rates in config.py): `own` - the user's aircraft in motion (position, forces, controls, gear, engines, weapons in
flight, time); `ai` - other aircraft (TCAS targets, multiplayer planes); `state` - everything else that may change in
flight (cockpit, systems, failures, weather, ATC); `slow` - configuration (aircraft file values, graphics, prefs,
joystick, network, version, strings); `snapshot` - static tables read once a flight (airfoil polars); `rare` - datarefs
X-Plane itself warns are slow to read (read whole through the Web API every minute, never per element over UDP).
A new X-Plane version brings new datarefs into the plan with no code change: the tier is chosen by the name's path.
"""

from __future__ import annotations

import os
import re
from dataclasses import dataclass, field
from pathlib import Path

TIERS = ("own", "ai", "state", "slow", "snapshot", "rare")

#: A byte[] without a length: elements read over UDP when the Web API is not there.
UNKNOWN_BYTES = 256

# First match wins: (tier, name prefix or regex).
_RULES: list[tuple[str, str]] = [
    ("rare", r"@slow"),  # marked below from the description
    ("ai", "sim/cockpit2/tcas/targets/"),
    ("ai", "sim/multiplayer/"),
    ("ai", "sim/cockpit2/tcas/indicators/relative_"),
    ("snapshot", "sim/airfoils/"),
    ("own", "sim/flightmodel/position/"),
    ("own", "sim/flightmodel/forces/"),
    ("own", "sim/flightmodel/controls/"),
    ("own", "sim/flightmodel/misc/"),
    ("own", "sim/flightmodel/movingparts/"),
    ("own", "sim/flightmodel/engine/"),
    ("own", "sim/flightmodel/failures/onground"),
    ("own", "sim/flightmodel2/position/"),
    ("own", "sim/flightmodel2/controls/"),
    ("own", "sim/flightmodel2/gear/"),
    ("own", "sim/flightmodel2/misc/"),
    ("own", "sim/flightmodel2/engines/"),
    ("own", "sim/flightmodel2/wing/"),
    ("own", "sim/flightmodel2/rotors/"),
    ("own", "sim/cockpit2/controls/"),
    ("own", "sim/cockpit2/engine/actuators/"),
    ("own", "sim/cockpit2/engine/indicators/"),
    ("own", "sim/cockpit2/gauges/indicators/"),
    ("own", "sim/weapons/"),
    ("own", "sim/time/"),
    ("own", "sim/joystick/yoke_"),
    ("own", "sim/joystick/joystick_axis_values"),
    ("slow", "sim/aircraft/"),
    ("slow", "sim/aircraft2/"),
    ("slow", "sim/graphics/"),
    ("slow", "sim/operation/prefs/"),
    ("slow", "sim/operation/sound/"),
    ("slow", "sim/operation/override/"),
    ("slow", "sim/operation/windows/"),
    ("slow", "sim/joystick/"),
    ("slow", "sim/network/"),
    ("slow", "sim/version/"),
    ("slow", "sim/csl/"),
    ("slow", "sim/physics/"),
    ("slow", "sim/world/"),
    ("slow", "sim/test/"),
]


@dataclass
class Dataref:
    name: str  # as written, may end in "[n]"
    base: str  # int | float | double | byte
    dims: tuple[int, ...]  # () scalar; (0,) byte[] of unknown length
    writable: bool
    units: str
    desc: str
    replaced: bool = False
    tier: str = "state"
    #: An `own` array: elements from here on are recorded at the `state` rate (engines 9-16 of a 16-engine array).
    split: int | None = None

    @property
    def length(self) -> int:
        """Elements (1 for a scalar); a byte[] of unknown length counts UNKNOWN_BYTES."""
        if not self.dims:
            return 1
        n = 1
        for d in self.dims:
            n *= d or UNKNOWN_BYTES
        return n

    @property
    def is_string(self) -> bool:
        return self.base == "byte" and (self.units.lower() in ("string", "byte[8]") or "string" in self.units.lower()
                                        or "character" in self.desc.lower())

    @property
    def slow_warning(self) -> bool:
        return "slow dataref" in self.desc.lower()

    def tier_at(self, i: int) -> str:
        """The tier of flat element `i`."""
        return "state" if self.split is not None and i >= self.split else self.tier

    def elements(self) -> list[str]:
        """The names RREF asks for: `name` for a scalar, `name[i]` for every flat element of an array."""
        if not self.dims:
            return [self.name]
        return [f"{self.name}[{i}]" for i in range(self.length)]


_TYPE = re.compile(r"^(int|float|double|byte)((?:\[\d*\])*)$")


def parse(text: str) -> tuple[dict, list[Dataref]]:
    """DataRefs.txt as (header, datarefs). Unknown lines are skipped, never fatal."""
    lines = text.splitlines()
    header: dict = {}
    if lines and "\t" not in lines[0]:
        parts = lines[0].split(None, 2)
        header = {"format": parts[0] if parts else "", "build": parts[1] if len(parts) > 1 else "",
                  "date": parts[2] if len(parts) > 2 else ""}
        lines = lines[1:]
    out: list[Dataref] = []
    seen: set[str] = set()
    for ln in lines:
        cols = ln.rstrip("\r\n").split("\t")
        if len(cols) < 2 or not cols[0].startswith(("sim/", "laminar/", "xpilot/")) and "/" not in cols[0]:
            continue
        name, typ = cols[0].strip(), cols[1].strip()
        m = _TYPE.match(typ)
        if not m or name in seen:
            continue
        seen.add(name)
        dims = tuple(int(d) if d else 0 for d in re.findall(r"\[(\d*)\]", m.group(2)))
        rest = cols[5:] if len(cols) > 5 else []
        d = Dataref(name=name, base=m.group(1), dims=dims, writable=(len(cols) > 2 and cols[2].strip() == "y"),
                    units=cols[3].strip() if len(cols) > 3 else "", desc=cols[4].strip() if len(cols) > 4 else "",
                    replaced=any("REPLACED" in r for r in rest) or "REPLACED" in ln)
        d.tier = tier_of(d)
        d.split = split_of(d)
        out.append(d)
    return header, out


def tier_of(d: Dataref) -> str:
    if d.slow_warning:
        return "rare"
    if d.base == "byte" and d.is_string and not d.name.startswith("sim/cockpit2/tcas/targets/"):
        return "slow"
    if d.name.startswith("sim/weapons/"):
        field_ = d.name.rsplit("/", 1)[-1]
        return "own" if field_ in WEAPON_MOTION or d.name.startswith("sim/weapons/shell/") else "slow"
    for tier, prefix in _RULES:
        if prefix.startswith("@"):
            continue
        if d.name.startswith(prefix):
            return tier
    return "state"


#: Weapons in flight move every frame: these go at the own rate, the weapons' fixed data with the slow ones.
WEAPON_MOTION = {"x", "y", "z", "vx", "vy", "vz", "the", "psi", "phi", "q1", "q2", "q3", "q4", "Prad", "Qrad", "Rrad",
                 "V_msc", "AV_msc", "action_mode", "firing", "armed", "target_index", "dist_targ", "dist_point",
                 "time_point", "free_flyer", "targ_lat", "targ_lon", "targ_h", "total_weapon_mass_now",
                 "fuel_warhead_mass_now", "del_psi", "del_the", "rudd_rat", "elev_rat", "fx_axis", "fy_axis",
                 "fz_axis", "L", "M", "N", "next_bull_time", "bul_rounds"}
#: Arrays this long in the own tier are the 16-engine (or 16-prop) arrays: the first 8 elements at the own rate.
ENGINE_ARRAY, ENGINE_FAST = 16, 8
#: Longer own-tier arrays (wing elements, raw joystick axes) go at the state rate.
OWN_ARRAY_MAX = 10


def split_of(d: Dataref) -> int | None:
    if d.tier != "own" or not d.dims:
        return None
    if d.name.startswith("sim/weapons/") or d.length <= OWN_ARRAY_MAX:
        return None
    if d.length == ENGINE_ARRAY:
        return ENGINE_FAST
    return 0  # every element at the state rate


def tier_of_name(name: str) -> str:
    """The tier of a dataref only the Web API lists (a plugin's or aircraft's own): by its path like the rest."""
    return tier_of(Dataref(name=name, base="float", dims=(), writable=False, units="", desc=""))


# ------------------------------------------------------------------ the install


def steam_libraries() -> list[Path]:
    roots = []
    for base in (os.environ.get("ProgramFiles(x86)"), os.environ.get("ProgramFiles")):
        if base:
            roots.append(Path(base) / "Steam")
    out: list[Path] = []
    for root in roots:
        vdf = root / "steamapps" / "libraryfolders.vdf"
        if not vdf.is_file():
            continue
        out.append(root)
        try:
            text = vdf.read_text(encoding="utf-8", errors="replace")
        except OSError:
            continue
        for m in re.finditer(r'"path"\s+"([^"]+)"', text):
            p = Path(m.group(1).replace("\\\\", "\\"))
            if p not in out:
                out.append(p)
    return out


def _install_txt() -> list[Path]:
    """X-Plane's own installer notes where each install lives: `x-plane_install_12.txt` in the user's app data."""
    out = []
    base = os.environ.get("LOCALAPPDATA")
    if base:
        f = Path(base) / "x-plane_install_12.txt"
        try:
            for ln in f.read_text(encoding="utf-8", errors="replace").splitlines():
                if ln.strip():
                    out.append(Path(ln.strip()))
        except OSError:
            pass
    return out


def is_install(p: Path) -> bool:
    return (p / "Resources" / "plugins" / "DataRefs.txt").is_file()


def find_install(given: str | None = None) -> Path | None:
    """X-Plane 12's folder: the one given, else the installer's note, Steam libraries, the usual places."""
    if given:
        p = Path(given)
        return p if is_install(p) else None
    env = os.environ.get("HEAT3D_XPLANE")
    cands = [Path(env)] if env else []
    cands += _install_txt()
    cands += [lib / "steamapps" / "common" / "X-Plane 12" for lib in steam_libraries()]
    for drive in "CDEFGH":
        cands += [Path(f"{drive}:/X-Plane 12"), Path(f"{drive}:/Games/X-Plane 12")]
    for c in cands:
        if is_install(c):
            return c
    return None


def datarefs_file(install: Path) -> Path:
    return install / "Resources" / "plugins" / "DataRefs.txt"


def load(install: Path) -> tuple[dict, list[Dataref]]:
    return parse(datarefs_file(install).read_text(encoding="utf-8", errors="replace"))


def version(install: Path) -> str | None:
    """`12.4.3-r2` from the first line of Log.txt, else DataRefs.txt's build number."""
    try:
        with (install / "Log.txt").open(encoding="utf-8", errors="replace") as f:
            m = re.search(r"X-Plane (\d[\w.\-]+)", f.readline())
            if m:
                return m.group(1)
    except OSError:
        pass
    try:
        return "DataRefs " + load(install)[0].get("build", "")
    except OSError:
        return None


# ------------------------------------------------------------------ counts


@dataclass
class Counts:
    datarefs: int = 0
    elements: int = 0
    by_type: dict = field(default_factory=dict)
    by_tier: dict = field(default_factory=dict)
    by_tier_elements: dict = field(default_factory=dict)
    writable: int = 0
    replaced: int = 0
    unknown_length: int = 0


def counts(refs: list[Dataref]) -> Counts:
    c = Counts()
    for d in refs:
        c.datarefs += 1
        c.elements += d.length
        t = d.base + ("[]" if d.dims else "")
        c.by_type[t] = c.by_type.get(t, 0) + 1
        c.by_tier[d.tier] = c.by_tier.get(d.tier, 0) + 1
        if d.split is None:
            c.by_tier_elements[d.tier] = c.by_tier_elements.get(d.tier, 0) + d.length
        else:
            c.by_tier_elements[d.tier] = c.by_tier_elements.get(d.tier, 0) + d.split
            c.by_tier_elements["state"] = c.by_tier_elements.get("state", 0) + d.length - d.split
        c.writable += d.writable
        c.replaced += d.replaced
        c.unknown_length += bool(d.dims and 0 in d.dims)
    return c
