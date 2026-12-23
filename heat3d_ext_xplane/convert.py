"""
A capture (one flight) as a 3DHeat match: `heat3d-xplane convert`.

Members of the `.3dheat` (simtable.py, container.py):

    table    the Tacview table: the own aircraft at every RPOS answer (Tacview's names: IAS, TAS, Mach, AOA, AOS, AGL,
             g's, Throttle, EngineRPM, FuelWeight, FuelFlowWeight, AirBrakes, Flaps, LandingGear, Tailhook, OnGround,
             Health, QNH, WindSpeed, WindDirection + lights, transponder, pause, failures, fire ...), every other
             aircraft X-Plane lists (TCAS targets 1-63, multiplayer planes 1-19) at every AI frame with every value
             X-Plane gives for it, weapons in flight; and the events at their place and time: spawn, despawn,
             takeoff, landing (touchdown rate and g), crash, failure/repaired/failure_armed (with the cause),
             fire, state (any annunciator, warning, light, gear, flaps, transponder, threat, team ... change),
             command (pilot and plugin commands, Web API), launch.
    flight   every own-tier element (DataRefs.txt names) at every frame it came: a wide table.
    props    every other dataref element (systems, cockpit, weather, failures, configuration, the Web API's
             plugin datarefs, airfoil tables) as a change: Time, Key, Value, Text.
    strings  the key dictionary: each dataref's first key and length, type, units, tier, route, description.
    units    one row per aircraft life (spawn, despawn, names, ids, takeoffs, landings).
    events   rows at no place: the recorder's notes (rates, Governor decisions, quiet, restarts) and costs.
    raw      every capture record whole (datagrams, Web API messages, notes) - nothing is lost.
    match    the match document (format heat3d-sim-recording v1).

Time is the recorder's clock (unix seconds) at arrival; a value is at most one frame of its tier late.
"""

from __future__ import annotations

import json
import math
import re
import shutil
import time
from collections import defaultdict
from pathlib import Path

import numpy as np

from . import __version__, airports as apt, capture, match_name, plan as plan_mod, protocol, simtable

FRAME_GAP = 0.004
KT = 0.514444
FPM = 0.00508

FAIL_MODES = {0: "always working", 1: "random (mean time between failures)", 2: "at a set time",
              3: "at a set speed", 4: "at a set altitude", 5: "on a key press", 6: "failed"}
SSR = {0: "off", 1: "standby", 2: "on (mode A)", 3: "alt (mode C)", 4: "test", 5: "GND (mode S)",
       6: "TA only (mode S)", 7: "TA/RA"}
THREAT = {-1: "unassigned", 0: "other", 1: "proximity", 2: "traffic advisory", 3: "resolution advisory (preventive)",
          4: "resolution advisory (corrective)"}
TEAM = {0: "Neutrals", 1: "Allies", 2: "Enemies"}
LIGHTS = {"LightBeacon": 1, "LightLanding": 2, "LightNav": 4, "LightStrobe": 8, "LightTaxi": 16}

#: Own aircraft: column -> (dataref, element, scale). SI units.
OWN = {
    "IAS": ("sim/flightmodel/position/indicated_airspeed", None, KT),
    "TAS": ("sim/flightmodel/position/true_airspeed", None, 1.0),
    "GroundSpeed": ("sim/flightmodel/position/groundspeed", None, 1.0),
    "Mach": ("sim/flightmodel/misc/machno", None, 1.0),
    "AOA": ("sim/flightmodel/position/alpha", None, 1.0),
    "AOS": ("sim/flightmodel/position/beta", None, 1.0),
    "VerticalSpeed": ("sim/flightmodel/position/vh_ind", None, 1.0),
    "VerticalGForce": ("sim/flightmodel/forces/g_nrml", None, 1.0),
    "LongitudinalGForce": ("sim/flightmodel/forces/g_axil", None, 1.0),
    "LateralGForce": ("sim/flightmodel/forces/g_side", None, 1.0),
    "Throttle": ("sim/cockpit2/engine/actuators/throttle_ratio_all", None, 1.0),
    "EngineRPM": ("sim/cockpit2/engine/indicators/engine_speed_rpm", 0, 1.0),
    "FuelWeight": ("sim/flightmodel/weight/m_fuel_total", None, 1.0),
    "AirBrakes": ("sim/flightmodel/controls/sbrkrat", None, 1.0),
    "Flaps": ("sim/flightmodel/controls/flaprat", None, 1.0),
    "LandingGear": ("sim/flightmodel2/gear/deploy_ratio", 0, 1.0),
    "Tailhook": ("sim/flightmodel/controls/tailhook_ratio", None, 1.0),
    "OnGround": ("sim/flightmodel/failures/onground_any", None, 1.0),
    "QNH": ("sim/weather/aircraft/qnh_pas", None, 1.0),
    "WindSpeed": ("sim/weather/aircraft/wind_now_speed_msc", None, 1.0),
    "WindDirection": ("sim/weather/aircraft/wind_now_direction_degt", None, 1.0),
    "OAT": ("sim/weather/aircraft/temperature_ambient_deg_c", None, 1.0),
    "TotalWeight": ("sim/flightmodel/weight/m_total", None, 1.0),
    "SquawkCode": ("sim/cockpit2/radios/actuators/transponder_code", None, 1.0),
    "SsrMode": ("sim/cockpit2/radios/actuators/transponder_mode", None, 1.0),
    "Paused": ("sim/time/paused", None, 1.0),
    "SimSpeed": ("sim/time/sim_speed_actual", None, 1.0),
    "Replay": ("sim/time/is_in_replay", None, 1.0),
    "Crashed": ("sim/flightmodel2/misc/has_crashed", None, 1.0),
    "FlightTime": ("sim/time/total_flight_time_sec", None, 1.0),
    "ZuluTime": ("sim/time/zulu_time_sec", None, 1.0),
    "FramePeriod": ("sim/time/framerate_period", None, 1.0),
    "Autopilot": ("sim/cockpit2/autopilot/servos_on", None, 1.0),
    "LightBeacon": ("sim/cockpit2/switches/beacon_on", None, 1.0),
    "LightLanding": ("sim/cockpit2/switches/landing_lights_on", None, 1.0),
    "LightNav": ("sim/cockpit2/switches/navigation_lights_on", None, 1.0),
    "LightStrobe": ("sim/cockpit2/switches/strobe_lights_on", None, 1.0),
    "LightTaxi": ("sim/cockpit2/switches/taxi_light_on", None, 1.0),
    "MasterCaution": ("sim/cockpit2/annunciators/master_caution", None, 1.0),
    "MasterWarning": ("sim/cockpit2/annunciators/master_warning", None, 1.0),
    "StallWarning": ("sim/flightmodel/failures/stallwarning", None, 1.0),
    "OverG": ("sim/flightmodel/failures/over_g", None, 1.0),
    "OverVne": ("sim/flightmodel/failures/over_vne", None, 1.0),
}
OWN_ARRAYS = {"FuelFlowWeight": "sim/cockpit2/engine/indicators/fuel_flow_kg_sec",
              "OnFire": "sim/flightmodel2/engines/is_on_fire", "EngineHealthMin": "sim/aircraft2/engine/engine_health"}
OWN_STRINGS = {"Name": "sim/aircraft/view/acf_ui_name", "Pilot": "sim/aircraft/view/acf_tailnum",
               "AircraftICAO": "sim/aircraft/view/acf_ICAO", "FlightId": "sim/cockpit2/radios/actuators/flight_id"}
RPOS_COLS = {"VX": "vx", "VY": "vy", "VZ": "vz", "P": "p", "Q": "q", "R": "r"}

TCAS = "sim/cockpit2/tcas/targets/"
AI_NAMES = {"position/lat": "Latitude", "position/lon": "Longitude", "position/ele": "Altitude",
            "position/psi": "Heading", "position/the": "Pitch", "position/phi": "Roll", "modeS_id": "ModeSId",
            "modeC_code": "SquawkCode", "ssr_mode": "SsrMode", "threat": "Threat",
            "position/weight_on_wheels": "OnGround", "position/gear_deploy": "LandingGear",
            "position/flap_ratio": "Flaps", "position/flap_ratio2": "Flaps2", "position/speedbrake_ratio": "AirBrakes",
            "position/slat_ratio": "Slats", "position/wing_sweep": "WingSweep", "position/throttle": "Throttle",
            "position/lights": "Lights", "position/V_msc": "TAS", "position/vertical_speed": "VerticalSpeed",
            "position/hpath": "Track", "position/vpath": "FlightPathAngle", "wake/mass_kg": "Mass",
            "wake/wing_span_m": "WingSpan", "wake/wing_area_m2": "WingArea", "wake/wake_cat": "WakeCat",
            "wake/lift_N": "Lift", "wake/aoa": "AOA"}
AI_STRINGS = {"flight_id": "Pilot", "icao_type": "Name"}
AI_REL = {"sim/cockpit2/tcas/indicators/relative_bearing_degs": "RelBearing",
          "sim/cockpit2/tcas/indicators/relative_distance_mtrs": "RelDistance",
          "sim/cockpit2/tcas/indicators/relative_altitude_mtrs": "RelAltitude"}
SLOTS = 64
MP = re.compile(r"^sim/multiplayer/position/plane(\d+)_(.+)$")
#: Continuous ratios whose class (up / moving / down) makes a state event.
AI_CLASS = ("LandingGear", "Flaps", "AirBrakes")
AI_DISCRETE = ("SsrMode", "SquawkCode", "Threat", "Lights", "TeamStatus")

EVENT_PREFIXES = ("sim/operation/failures/rel_", "sim/cockpit2/annunciators/", "sim/flightmodel/failures/",
                  "sim/flightmodel2/misc/has_crashed", "sim/flightmodel2/engines/is_on_fire",
                  "sim/aircraft2/engine/engine_health", "sim/time/paused", "sim/time/is_in_replay",
                  "sim/time/sim_speed", "sim/cockpit2/tcas/indicators/tcas_", "sim/weapons/action_mode",
                  "sim/cockpit2/switches/", "sim/cockpit2/controls/gear_handle_down",
                  "sim/cockpit2/autopilot/autopilot_on", "sim/cockpit2/autopilot/servos_on",
                  "sim/cockpit2/radios/actuators/transponder_", "sim/operation/failures/enable_random_failures")
#: Float datarefs that still make events (all other event datarefs are ints: switches, enums, flags).
FLOAT_EVENTS = {"sim/flightmodel2/engines/is_on_fire", "sim/aircraft2/engine/engine_health", "sim/time/sim_speed"}
#: Continuous values among the event prefixes: ice ratios and engine health change in small steps.
NO_EVENT = re.compile(r"_ice|ice_|frm_ice|/ice_delta|smoking$")


def _fnum(v) -> float:
    try:
        f = float(v)
        return f if math.isfinite(f) else math.nan
    except (TypeError, ValueError):
        return math.nan


def _class(v: float) -> str:
    if not math.isfinite(v):
        return ""
    return "up" if v < 0.01 else "down" if v > 0.99 else "moving"


class Store:
    """Current value of every key: plan keys in an array (+1 NaN slot for "none"), Web-only datarefs in a dict."""

    def __init__(self, plan: plan_mod.Plan):
        self.plan = plan
        self.n = plan.n_keys
        self.cur = np.full(self.n + 1, np.nan, dtype=np.float64)
        self.dyn: dict[str, tuple[int, int]] = {}  # web-only dataref -> (first key, length)
        self.dyn_cur: dict[int, float] = {}
        self.dyn_type: dict[str, str] = {}
        self.next_dyn = self.n + 1
        self.text: dict[int, str] = {}  # first key of a string dataref -> its text

    def get(self, name: str, i: int | None = None) -> float:
        k = self.plan.key_of(name, i)
        if k is None:
            d = self.dyn.get(name)
            return self.dyn_cur.get(d[0] + (i or 0), math.nan) if d else math.nan
        return float(self.cur[k])

    def string(self, name: str) -> str:
        k = self.plan.key_of(name)
        if k is None:
            d = self.dyn.get(name)
            return self.text.get(d[0], "") if d else ""
        if k in self.text:
            return self.text[k]
        i = self.plan.by_name[name]
        return bytes_text(self.cur[k:k + self.plan.refs[i].length])

    def dyn_key(self, name: str, length: int, vtype: str) -> int:
        """First key of a dataref only the Web API has; a longer array than before gets new keys."""
        d = self.dyn.get(name)
        if d is None or d[1] < length:
            self.dyn[name] = (self.next_dyn, max(length, 1))
            self.next_dyn += max(length, 1)
            self.dyn_type[name] = vtype
        return self.dyn[name][0]


def bytes_text(vals) -> str:
    b = bytearray()
    for v in vals:
        if not math.isfinite(v) or v == 0:
            break
        b.append(int(v) & 0xFF)
    return b.decode("utf-8", "replace")


class Writers:
    """The side tables, written in chunks."""

    def __init__(self, folder: Path, stem: str, own_names: list[str], raw: bool):
        import pyarrow as pa
        import pyarrow.parquet as pq

        self.pa, self.pq = pa, pq
        self.folder, self.stem = folder, stem
        self.props_schema = pa.schema([("Time", pa.float64()), ("Key", pa.int32()), ("Value", pa.float64()),
                                       ("Text", pa.string())])
        self.props = pq.ParquetWriter(str(folder / f"{stem}.props.parquet"), self.props_schema, compression="zstd",
                                      compression_level=9)
        self.pt, self.pk, self.pv, self.px = [], [], [], []
        self.own_names = own_names
        fields = [("Time", pa.float64())] + [(n, pa.float32()) for n in own_names]
        self.flight_schema = pa.schema(fields)
        self.flight = pq.ParquetWriter(str(folder / f"{stem}.flight.parquet"), self.flight_schema,
                                       compression="zstd", compression_level=9) if own_names else None
        self.ft: list[float] = []
        self.fr: list[np.ndarray] = []
        self.raw = None
        if raw:
            self.raw_schema = pa.schema([("Time", pa.float64()), ("Kind", pa.string()), ("Payload", pa.binary())])
            self.raw = pq.ParquetWriter(str(folder / f"{stem}.raw.parquet"), self.raw_schema, compression="zstd",
                                        compression_level=6)
        self.rt, self.rk, self.rp = [], [], []
        self.counts = defaultdict(int)

    def prop(self, t: float, key: int, value: float, text: str = "") -> None:
        self.pt.append(t)
        self.pk.append(key)
        self.pv.append(value)
        self.px.append(text)
        if len(self.pt) >= 200_000:
            self.flush_props()

    def flush_props(self) -> None:
        if self.pt:
            pa = self.pa
            self.props.write_table(pa.table({"Time": pa.array(self.pt, pa.float64()),
                                             "Key": pa.array(self.pk, pa.int32()),
                                             "Value": pa.array(self.pv, pa.float64()),
                                             "Text": pa.array(self.px, pa.string())}, schema=self.props_schema))
            self.counts["props"] += len(self.pt)
            self.pt, self.pk, self.pv, self.px = [], [], [], []

    def frame(self, t: float, row: np.ndarray) -> None:
        if self.flight is None:
            return
        self.ft.append(t)
        self.fr.append(row.astype(np.float32))
        if len(self.ft) >= 5000:
            self.flush_flight()

    def flush_flight(self) -> None:
        if self.flight is None or not self.ft:
            return
        pa = self.pa
        m = np.vstack(self.fr)
        cols = [pa.array(self.ft, pa.float64())] + [pa.array(m[:, j]) for j in range(m.shape[1])]
        self.flight.write_table(pa.Table.from_arrays(cols, schema=self.flight_schema))
        self.counts["flight"] += len(self.ft)
        self.ft, self.fr = [], []

    def raw_rec(self, t: float, kind: int, payload: bytes) -> None:
        if self.raw is None:
            return
        self.rt.append(t)
        self.rk.append(capture.KIND_NAMES.get(kind, str(kind)))
        self.rp.append(payload)
        if len(self.rt) >= 50_000:
            self.flush_raw()

    def flush_raw(self) -> None:
        if self.raw is not None and self.rt:
            pa = self.pa
            self.raw.write_table(pa.table({"Time": pa.array(self.rt, pa.float64()), "Kind": pa.array(self.rk),
                                           "Payload": pa.array(self.rp, pa.binary())}, schema=self.raw_schema))
            self.counts["raw"] += len(self.rt)
            self.rt, self.rk, self.rp = [], [], []

    def close(self) -> None:
        self.flush_props()
        self.props.close()
        self.flush_flight()
        if self.flight is not None:
            self.flight.close()
        self.flush_raw()
        if self.raw is not None:
            self.raw.close()


class AI:
    """The other aircraft: every TCAS target / multiplayer field as a slot matrix of keys."""

    def __init__(self, plan: plan_mod.Plan, store: Store):
        self.store = store
        none = plan.n_keys  # the NaN slot
        cols: list[str] = []
        keys: list[np.ndarray] = []
        self.strings: dict[str, tuple[int, int]] = {}  # column -> (first key, bytes per slot)
        mp: dict[str, np.ndarray] = {}
        for d, k0 in zip(plan.refs, plan.first_key):
            n = d.name
            if n.startswith(TCAS):
                rel = n[len(TCAS):]
                if d.base == "byte":
                    if d.length >= SLOTS:
                        col = AI_STRINGS.get(rel) or "TCAS_" + rel.replace("/", "_")
                        self.strings[col] = (k0, d.length // SLOTS)
                    continue
                if d.length == SLOTS:
                    cols.append(AI_NAMES.get(rel) or "TCAS_" + rel.replace("/", "_"))
                    keys.append(k0 + np.arange(SLOTS))
            elif n in AI_REL and d.length == SLOTS:
                cols.append(AI_REL[n])
                keys.append(k0 + np.arange(SLOTS))
            elif (m := MP.match(n)) is not None and d.base != "byte":
                slot, f = int(m.group(1)), m.group(2)
                if slot >= SLOTS:
                    continue
                for i in range(d.length):
                    col = "MP_" + f + (f"_{i}" if d.dims else "")
                    arr = mp.setdefault(col, np.full(SLOTS, none))
                    arr[slot] = k0 + i
            elif n.startswith("sim/multiplayer/") and d.length == 20 and d.base != "byte":
                col = "TeamStatus" if n.endswith("combat/team_status") else "MP20_" + n.split("/", 2)[2].replace("/", "_")
                arr = np.full(SLOTS, none)
                arr[:20] = k0 + np.arange(20)
                mp[col] = arr
        for col, arr in mp.items():
            cols.append(col)
            keys.append(arr)
        self.cols = cols
        self.K = np.vstack(keys) if keys else np.zeros((0, SLOTS), dtype=np.int64)
        self.row = {c: i for i, c in enumerate(cols)}
        self.objects: dict[int, str] = {}  # slot -> object id
        self.last: dict[int, dict] = {}  # slot -> last row
        self.born: dict[str, int] = defaultdict(int)

    def matrix(self) -> np.ndarray:
        return self.store.cur[self.K] if self.K.size else np.zeros((0, SLOTS))

    def text(self, col: str, slot: int) -> str:
        k0, per = self.strings[col]
        return bytes_text(self.store.cur[k0 + slot * per:k0 + (slot + 1) * per])

    def value(self, M: np.ndarray, col: str, slot: int) -> float:
        i = self.row.get(col)
        return float(M[i, slot]) if i is not None else math.nan


class Converter:
    def __init__(self, path: Path, out: Path, install: Path | None = None, log=print, raw: bool = True,
                 airport_list=None, work: Path | None = None):
        self.path, self.out, self.install, self.log, self.with_raw = Path(path), Path(out), install, log, raw
        # `<out>/xplane`, or `out` itself when it is the game's folder already (the library's `converted/xplane`).
        self.game_out = self.out if self.out.name == "xplane" else self.out / "xplane"
        self.airport_list = airport_list
        self.work = work

    # ------------------------------------------------------------ pass 1: what the flight is

    def survey(self) -> dict:
        info = {"plan": None, "notes": [], "costs": [], "first_fix": None, "on_ground": None, "start": None,
                "end": None, "web": None, "records": defaultdict(int), "udp_bytes": 0}
        plan = None
        ground_key = None
        for kind, t, p in capture.read(self.path):
            info["records"][capture.KIND_NAMES.get(kind, str(kind))] += 1
            info["start"] = t if info["start"] is None else info["start"]
            info["end"] = t
            if kind == capture.PLAN and plan is None:
                info["plan"] = json.loads(p)
                plan = plan_mod.from_doc(info["plan"])
                ground_key = plan.key_of("sim/flightmodel/failures/onground_any")
            elif kind == capture.NOTE:
                info["notes"].append((t, json.loads(p)))
            elif kind == capture.COST:
                info["costs"].append(json.loads(p))
            elif kind == capture.HTTP and info["web"] is None:
                doc = json.loads(p)
                if doc.get("what") == "datarefs":
                    info["web"] = {"version": doc.get("version"), "capabilities": doc.get("capabilities"),
                                   "listed": len(doc.get("data", []))}
            elif kind == capture.UDP:
                info["udp_bytes"] += len(p)
                if info["first_fix"] is None and p[:4] == b"RPOS":
                    try:
                        r = protocol.decode_rpos(p)
                        if not (r["lat"] == 0 and r["lon"] == 0):
                            info["first_fix"] = (r["lat"], r["lon"], r["ele"], t)
                    except ValueError:
                        pass
                elif info["on_ground"] is None and ground_key is not None and p[:4] == b"RREF":
                    try:
                        pairs = protocol.decode_rref(p)
                        hit = pairs["v"][pairs["i"] == ground_key]
                        if hit.size:
                            info["on_ground"] = bool(hit[0] >= 0.5)
                    except ValueError:
                        pass
        if info["plan"] is None:
            raise ValueError(f"{self.path.name}: no recording plan in the capture")
        return info

    # ------------------------------------------------------------ pass 2

    def run(self) -> Path | None:
        info = self.survey()
        plan = plan_mod.from_doc(info["plan"])
        if info["first_fix"] is None:
            self.log(f"{self.path.name}: no position in it (X-Plane never sent RPOS): nothing to convert")
            return None
        lat0, lon0 = round(info["first_fix"][0]), round(info["first_fix"][1])
        self.project = simtable.tangent_plane(lat0, lon0)
        self.geo = {"lat0": float(lat0), "lon0": float(lon0)}
        self.plan, self.info = plan, info
        store = self.store = Store(plan)
        ai = self.ai = AI(plan, store)

        # the own tier's elements (wide flight table), and which keys raise events
        own_keys, own_names = [], []
        tier_of_key = np.zeros(plan.n_keys + 1, dtype=np.int8)  # 1 own, 2 ai, 3 other
        self.event_key = np.zeros(plan.n_keys + 1, dtype=bool)
        self.key_ref = np.zeros(plan.n_keys + 1, dtype=np.int32)
        self.string_first: dict[int, int] = {}
        for ri, (d, k0) in enumerate(zip(plan.refs, plan.first_key)):
            self.key_ref[k0:k0 + d.length] = ri
            for i in range(d.length):
                t = d.tier_at(i) if d.dims else d.tier
                tier_of_key[k0 + i] = 1 if t == "own" else 2 if t == "ai" else 3
            if d.tier == "own" and plan.route.get("own") == "udp":
                for i, n in enumerate(d.elements()):
                    if (d.tier_at(i) if d.dims else d.tier) == "own":
                        own_keys.append(k0 + i)
                        own_names.append(n)
            if d.name.startswith(EVENT_PREFIXES) and not NO_EVENT.search(d.name) and (
                    d.base == "int" or d.name in FLOAT_EVENTS):
                self.event_key[k0:k0 + d.length] = True
            if d.base == "byte" and d.is_string:
                for i in range(d.length):
                    self.string_first[k0 + i] = k0
        self.tier_of_key = tier_of_key
        own_keys_arr = np.array(own_keys, dtype=np.int64)

        stem_tmp = "xplane-" + self.path.stem
        work = self.work or (self.game_out / f".work-{self.path.stem}")
        work.mkdir(parents=True, exist_ok=True)
        self.writers = Writers(work, stem_tmp, own_names, self.with_raw)
        self.failed: dict[int, str] = {}
        self.own_cols = [(c, plan.key_of(n, i), sc) for c, (n, i, sc) in OWN.items()]
        self.min_ai_dt = 0.5 / max(plan.hz.get("ai", 20), 1)
        self.last_ai_t = -1e18
        schema = self.table_schema()
        extra = [c for c in schema.columns() if c not in simtable.ACMI_ORDER]
        self.table = simtable.SimTable(work / f"{stem_tmp}.parquet", schema, simtable.hints(self.geo, extra),
                                       self.footer(), chunk_rows=50_000)
        self.events_rows: list[dict] = []
        self.units: dict[str, dict] = {}
        self.web_ids: dict[int, str] = {}
        self.web_types: dict[str, str] = {}
        self.cmd_ids: dict[int, str] = {}
        self.own_fix: dict | None = None
        self.own_events: list = []
        self.weapons: dict[int, str] = {}
        self.weapon_n = 0
        self.recording = self.path.stem

        frame_t = None
        frame_own = frame_ai = False
        rpos = None
        for kind, t, p in capture.read(self.path):
            self.writers.raw_rec(t, kind, p)
            if kind == capture.UDP:
                if frame_t is not None and t - frame_t > FRAME_GAP:
                    self.end_frame(frame_t, rpos, frame_own, frame_ai, own_keys_arr)
                    frame_t, frame_own, frame_ai, rpos = None, False, False, None
                if frame_t is None:
                    frame_t = t
                if p[:4] == b"RPOS":
                    try:
                        rpos = protocol.decode_rpos(p)
                    except ValueError:
                        pass
                elif p[:4] == b"RREF":
                    try:
                        pairs = protocol.decode_rref(p)
                    except ValueError:
                        continue
                    o, a = self.udp_values(t, pairs)
                    frame_own |= o
                    frame_ai |= a
                continue
            if frame_t is not None:
                self.end_frame(frame_t, rpos, frame_own, frame_ai, own_keys_arr)
                frame_t, frame_own, frame_ai, rpos = None, False, False, None
            if kind == capture.WEB:
                self.web_message(t, p)
            elif kind == capture.HTTP:
                self.http_doc(t, json.loads(p))
            elif kind == capture.SNAP:
                doc = json.loads(p)
                self.web_ids.update({int(k): v for k, v in doc.get("ids", {}).items()})
                self.web_values(t, doc.get("values", {}))
            elif kind == capture.NOTE:
                doc = json.loads(p)
                self.events_rows.append({"Time": t, "Event": "recorder", "Detail": doc.get("what", ""),
                                         "Data": json.dumps(doc, default=str)})
            elif kind == capture.COST:
                self.events_rows.append({"Time": t, "Event": "cost", "Data": p.decode("utf-8", "replace")})
        if frame_t is not None:
            self.end_frame(frame_t, rpos, frame_own, frame_ai, own_keys_arr)
        for slot in list(ai.objects):
            self.despawn(info["end"], slot, "recording ended")
        self.writers.close()
        return self.write(work, stem_tmp)

    # ------------------------------------------------------------ values

    def udp_values(self, t: float, pairs) -> tuple[bool, bool]:
        idx = pairs["i"].astype(np.int64)
        ok = (idx >= 0) & (idx < self.plan.n_keys)
        idx, vals = idx[ok], pairs["v"][ok].astype(np.float64)
        if not idx.size:
            return False, False
        tiers = self.tier_of_key[idx]
        cur = self.store.cur
        other = tiers == 3
        if other.any():
            ki, vi = idx[other], vals[other]
            old = cur[ki]
            changed = ~((old == vi) | (np.isnan(old) & np.isnan(vi)))
            if changed.any():
                ck, cv, co = ki[changed], vi[changed], old[changed]
                cur[ck] = cv
                strings = set()
                for k, v, ov in zip(ck.tolist(), cv.tolist(), co.tolist()):
                    first = self.string_first.get(k)
                    if first is not None:
                        strings.add(first)
                        continue
                    self.writers.prop(t, k, v)
                    if self.event_key[k]:
                        self.own_change(t, k, ov, v)
                for first in strings:
                    self.string_changed(t, first)
        rest = ~other
        if rest.any():
            ki, vi = idx[rest], vals[rest]
            ev = self.event_key[ki]
            if ev.any():
                for k, v in zip(ki[ev].tolist(), vi[ev].tolist()):
                    ov = float(cur[k])
                    if not (ov == v or (math.isnan(ov) and math.isnan(v))):
                        cur[k] = v
                        self.own_change(t, k, ov, v)
            cur[ki] = vi
        return bool((tiers == 1).any()), bool((tiers == 2).any())

    def string_changed(self, t: float, first: int) -> None:
        ri = int(self.key_ref[first])
        d = self.plan.refs[ri]
        text = bytes_text(self.store.cur[first:first + d.length])
        if self.store.text.get(first) != text:
            self.store.text[first] = text
            self.writers.prop(t, first, math.nan, text)

    def web_message(self, t: float, payload: bytes) -> None:
        try:
            doc = json.loads(payload)
        except ValueError:
            return
        typ = doc.get("type")
        if typ == "dataref_update_values":
            self.web_values(t, doc.get("data", {}))
        elif typ == "command_update_is_active":
            for ident, active in doc.get("data", {}).items():
                name = self.cmd_ids.get(int(ident), f"command {ident}")
                self.own_event(t, "command", name, to="1" if active else "0", cause="pilot, key, or plugin")

    def http_doc(self, t: float, doc: dict) -> None:
        what = doc.get("what")
        if what == "datarefs":
            self.web_ids = {int(d["id"]): d["name"] for d in doc.get("data", []) if "id" in d}
            self.web_types = {d["name"]: d.get("value_type", "") for d in doc.get("data", []) if "name" in d}
        elif what == "commands":
            self.cmd_ids = {int(c["id"]): c.get("name", "") for c in doc.get("data", []) if "id" in c}
        elif what == "value" and doc.get("data") is not None:
            self.set_named(t, doc.get("name", ""), doc["data"])

    def web_values(self, t: float, data: dict) -> None:
        for ident, v in data.items():
            try:
                name = self.web_ids.get(int(ident))
            except ValueError:
                name = None
            if name:
                self.set_named(t, name, v)

    def set_named(self, t: float, name: str, v) -> None:
        """A whole value from the Web API (scalar, array, or base64 bytes) into the store, changes as props."""
        store = self.store
        k0 = self.plan.key_of(name)
        vtype = self.web_types.get(name, "")
        if isinstance(v, str):
            from .webapi import decode_data

            raw = decode_data(v)
            text = raw.split(b"\0", 1)[0].decode("utf-8", "replace") if isinstance(raw, bytes) else str(v)
            first = k0 if k0 is not None else store.dyn_key(name, 1, vtype or "data")
            if store.text.get(first) != text:
                store.text[first] = text
                self.writers.prop(t, first, math.nan, text)
            if k0 is not None and isinstance(raw, bytes):
                d = self.plan.refs[self.plan.by_name[name]]
                n = min(len(raw), d.length)
                store.cur[k0:k0 + d.length] = 0.0
                store.cur[k0:k0 + n] = np.frombuffer(raw[:n], dtype=np.uint8)
            return
        vals = v if isinstance(v, list) else [v]
        if k0 is None:
            k0 = store.dyn_key(name, len(vals), vtype)
            for i, x in enumerate(vals):
                f = _fnum(x)
                old = store.dyn_cur.get(k0 + i, math.nan)
                if not (old == f or (math.isnan(old) and math.isnan(f))):
                    store.dyn_cur[k0 + i] = f
                    self.writers.prop(t, k0 + i, f)
            return
        d = self.plan.refs[self.plan.by_name[name]]
        for i, x in enumerate(vals[:d.length]):
            k = k0 + i
            f = _fnum(x)
            old = float(store.cur[k])
            if old == f or (math.isnan(old) and math.isnan(f)):
                continue
            store.cur[k] = f
            if self.tier_of_key[k] == 3:
                self.writers.prop(t, k, f)
            if self.event_key[k]:
                self.own_change(t, k, old, f)

    # ------------------------------------------------------------ frames

    def end_frame(self, t: float, rpos, own: bool, ai: bool, own_keys: np.ndarray) -> None:
        if own and own_keys.size:
            self.writers.frame(t, self.store.cur[own_keys])
        if rpos is not None and not (rpos["lat"] == 0 and rpos["lon"] == 0):
            self.own_row(t, rpos)
        if ai and t - self.last_ai_t >= self.min_ai_dt:
            self.last_ai_t = t
            self.ai_frame(t)

    def own_row(self, t: float, r: dict) -> None:
        s = self.store
        x, y = self.project(r["lat"], r["lon"])
        row = {"Time": t, "X": x, "Y": y, "Altitude": r["ele"], "Object": "own", "Heading": r["heading"],
               "Pitch": r["pitch"], "Roll": r["roll"], "Latitude": r["lat"], "Longitude": r["lon"], "AGL": r["agl"],
               "Type": "Air", "Recording": self.recording, "Inferred": ""}
        for col, f in RPOS_COLS.items():
            row[col] = r[f]
        for col, k, scale in self.own_cols:
            v = float(s.cur[k]) if k is not None else math.nan
            row[col] = v * scale if math.isfinite(v) else math.nan
        for col, name in OWN_ARRAYS.items():
            k = self.plan.key_of(name)
            if k is None:
                continue
            d = self.plan.refs[self.plan.by_name[name]]
            vals = s.cur[k:k + d.length]
            vals = vals[np.isfinite(vals)]
            if col == "FuelFlowWeight":
                row[col] = float(vals.sum()) if vals.size else math.nan
            elif col == "OnFire":
                row[col] = float(vals.max()) if vals.size else math.nan
            else:
                n = int(s.get("sim/aircraft/engine/acf_num_engines")) if math.isfinite(
                    s.get("sim/aircraft/engine/acf_num_engines")) else len(vals)
                row[col] = float(vals[:max(n, 1)].min()) if vals.size else math.nan
        for col, name in OWN_STRINGS.items():
            row[col] = s.string(name)
        sq = row.get("SquawkCode")
        row["Squawk"] = f"{int(sq):04d}" if isinstance(sq, float) and math.isfinite(sq) else ""
        crashed = row.get("Crashed")
        row["Health"] = 0.0 if crashed == 1.0 else 1.0
        row["FailedSystems"] = float(len(self.failed))
        row["Failed"] = "; ".join(sorted(self.failed.values()))
        self.own_fix = row
        self.table.add(row)
        u = self.units.setdefault("own", {"Object": "own", "Kind": "own aircraft", "Spawn": t, "Rows": 0})
        u["Despawn"] = t
        u["Rows"] += 1
        u["Name"], u["Pilot"] = row.get("Name", ""), row.get("Pilot", "")
        u["MaxAltitude"] = max(u.get("MaxAltitude", -1e9), r["ele"])
        for ev in self.own_events:
            self.place_event(ev, row)
        self.own_events = []
        self.weapons_frame(t, row)

    def own_event(self, t: float, event: str, detail: str, frm: str = "", to: str = "", cause: str = "",
                  dataref: str = "") -> None:
        ev = {"Time": t, "Object": "own", "Event": event, "Detail": detail, "From": frm, "To": to, "Cause": cause,
              "Dataref": dataref, "Recording": self.recording, "Inferred": ""}
        if self.own_fix is not None:
            self.place_event(ev, self.own_fix)
        else:
            self.own_events.append(ev)

    def place_event(self, ev: dict, at: dict) -> None:
        for c in ("X", "Y", "Altitude", "Latitude", "Longitude", "Heading", "Pitch", "Roll", "Name", "Pilot", "Type"):
            ev.setdefault(c, at.get(c))
        self.table.add(ev)

    def own_change(self, t: float, k: int, old: float, new: float) -> None:
        ri = int(self.key_ref[k])
        d = self.plan.refs[ri]
        el = k - self.plan.first_key[ri]
        name = d.name + (f"[{el}]" if d.dims else "")
        o = "" if math.isnan(old) else f"{old:g}"
        n = "" if math.isnan(new) else f"{new:g}"
        first = math.isnan(old)
        if d.name.startswith("sim/operation/failures/rel_"):
            label = d.desc or d.name.rsplit("/", 1)[-1]
            nv, ov = int(new) if math.isfinite(new) else -1, int(old) if math.isfinite(old) else -1
            if nv == 6 and ov != 6:
                self.failed[k] = label
                cause = ("set before the recording started" if first else
                         f"armed: {FAIL_MODES.get(ov, ov)}" if ov in (1, 2, 3, 4, 5) else
                         "set directly (failure screen, instructor or plugin)")
                ctx = self.context()
                self.own_event(t, "failure", label, FAIL_MODES.get(ov, o), "failed",
                               cause + (f"; {ctx}" if ctx else ""), name)
            elif ov == 6 and nv != 6:
                self.failed.pop(k, None)
                self.own_event(t, "repaired", label, "failed", FAIL_MODES.get(nv, n), "", name)
            elif not first:
                self.own_event(t, "failure_armed" if nv in (1, 2, 3, 4, 5) else "state", label,
                               FAIL_MODES.get(ov, o), FAIL_MODES.get(nv, n), "", name)
            elif nv in (1, 2, 3, 4, 5):
                self.own_event(t, "failure_armed", label, "", FAIL_MODES.get(nv, n), "armed before the recording",
                               name)
            return
        if first:
            return  # the first value of a dataref is its state, not a change
        if d.name == "sim/flightmodel2/misc/has_crashed":
            if new >= 0.5 > old:
                self.own_event(t, "crash", "the aircraft crashed", o, n, self.context() or "", name)
            elif old >= 0.5 > new:
                self.own_event(t, "reset", "crash state cleared", o, n, "", name)
            return
        if d.name == "sim/flightmodel/failures/onground_any":
            vs = self.store.get("sim/flightmodel/position/vh_ind")
            g = self.store.get("sim/flightmodel/forces/g_nrml")
            if new >= 0.5 > old:
                self.own_event(t, "landing", f"touchdown {vs:.2f} m/s ({vs / FPM:.0f} ft/min), {g:.2f} g", o, n,
                               "", name)
            elif old >= 0.5 > new:
                self.own_event(t, "takeoff", "left the ground", o, n, "", name)
            return
        if d.name == "sim/flightmodel2/engines/is_on_fire":
            if new > 0 and not old > 0:
                self.own_event(t, "fire", f"engine {el + 1} on fire", o, n, self.context() or "", name)
            elif old > 0 and not new > 0:
                self.own_event(t, "fire_out", f"engine {el + 1} fire out", o, n, "", name)
            return
        if d.name == "sim/weapons/action_mode":
            if new == 1 and old != 1:
                self.own_event(t, "launch", f"weapon station {el + 1}", o, n, "", name)
            elif new == 2:
                self.own_event(t, "weapon_end", f"weapon station {el + 1} destroyed", o, n, "", name)
            return
        if d.name == "sim/aircraft2/engine/engine_health":
            if abs(new - old) < 0.05 and not (new == 0 or old == 0):
                return
            self.own_event(t, "damage", f"engine {el + 1} health {new:.2f}", o, n, self.context() or "", name)
            return
        self.own_event(t, "state", d.desc[:120] or name, o, n, "", name)

    def context(self) -> str:
        s = self.store
        bits = []
        for name, label in (("sim/flightmodel/failures/over_g", "over the G limit"),
                            ("sim/flightmodel/failures/over_vne", "over Vne"),
                            ("sim/flightmodel/failures/over_vfe", "over Vfe"),
                            ("sim/flightmodel/failures/over_vle", "over Vle"),
                            ("sim/flightmodel2/misc/has_crashed", "crashed")):
            if s.get(name) >= 0.5:
                bits.append(label)
        if s.get("sim/operation/failures/enable_random_failures") >= 0.5:
            bits.append("random failures on")
        return ", ".join(bits)

    def weapons_frame(self, t: float, own: dict) -> None:
        """Weapons in flight (action_mode 1) as their own objects, placed from X-Plane's local coordinates."""
        s = self.store
        k_mode = self.plan.key_of("sim/weapons/action_mode")
        if k_mode is None:
            return
        lx, ly, lz = (s.get("sim/flightmodel/position/local_" + a) for a in "xyz")
        if not all(math.isfinite(v) for v in (lx, ly, lz)):
            return
        for i in range(25):
            mode = s.cur[k_mode + i]
            if mode != 1:
                self.weapons.pop(i, None)
                continue
            wx, wy, wz = (s.get(f"sim/weapons/{a}", i) for a in "xyz")
            if not all(math.isfinite(v) for v in (wx, wy, wz)):
                continue
            obj = self.weapons.get(i)
            if obj is None:
                self.weapon_n += 1
                obj = self.weapons[i] = f"weapon-{self.weapon_n}"
            east, up, south = wx - lx, wy - ly, wz - lz
            x, y = own["X"] + east, own["Y"] - south
            lat = own["Latitude"] + (-south) / 111_320.0
            lon = own["Longitude"] + east / (111_320.0 * max(math.cos(math.radians(own["Latitude"])), 1e-6))
            self.table.add({"Time": t, "X": x, "Y": y, "Altitude": own["Altitude"] + up, "Object": obj,
                              "Type": "Weapon", "Latitude": lat, "Longitude": lon,
                              "Heading": s.get("sim/weapons/psi", i), "Pitch": s.get("sim/weapons/the", i),
                              "Roll": s.get("sim/weapons/phi", i), "TAS": s.get("sim/weapons/V_msc", i),
                              "Launcher": "own", "Recording": self.recording, "Inferred": ""})

    # ------------------------------------------------------------ other aircraft

    def ai_frame(self, t: float) -> None:
        ai = self.ai
        M = ai.matrix()
        if not M.size:
            return
        ms_row = ai.row.get("ModeSId")
        la, lo = ai.row.get("Latitude"), ai.row.get("Longitude")
        for slot in range(1, SLOTS):  # slot 0 is the user's own aircraft
            ms = float(M[ms_row, slot]) if ms_row is not None else math.nan
            lat = float(M[la, slot]) if la is not None else math.nan
            lon = float(M[lo, slot]) if lo is not None else math.nan
            has_pos = math.isfinite(lat) and math.isfinite(lon) and not (lat == 0 and lon == 0)
            if math.isfinite(ms) and ms > 0:
                obj = f"{int(ms):06x}"
            elif has_pos:
                obj = f"slot{slot}"
            else:
                obj = None
            old = ai.objects.get(slot)
            if old is not None and obj != old:
                self.despawn(t, slot, "left the list" if obj is None else "slot taken by another aircraft")
            if obj is None or not has_pos:
                continue
            row = {"Time": t, "Object": obj, "Type": "Air", "Recording": self.recording, "Inferred": "",
                   "Slot": float(slot)}
            for c, i in ai.row.items():
                row[c] = float(M[i, slot])
            for c in ai.strings:
                row[c] = ai.text(c, slot)
            if math.isfinite(row.get("VerticalSpeed", math.nan)):
                row["VerticalSpeed"] *= FPM
            sq = row.get("SquawkCode", math.nan)
            row["Squawk"] = f"{int(sq):04d}" if math.isfinite(sq) else ""
            row["ModeS"] = obj if not obj.startswith("slot") else ""
            ts = row.get("TeamStatus", math.nan)
            row["Coalition"] = TEAM.get(int(ts), "") if math.isfinite(ts) else ""
            lights = row.get("Lights", math.nan)
            if math.isfinite(lights):
                for c, bit in LIGHTS.items():
                    row[c] = float(int(lights) & bit and 1)
            th = row.get("Threat", math.nan)
            row["ThreatName"] = THREAT.get(int(th), str(int(th))) if math.isfinite(th) else ""
            row["X"], row["Y"] = self.project(lat, lon)
            if old != obj:
                self.spawn(t, slot, obj, row)
            else:
                self.ai_changes(t, slot, obj, ai.last.get(slot, {}), row)
            ai.last[slot] = row
            self.table.add(row)
            u = self.units[obj]
            u["Despawn"] = t
            u["Rows"] += 1
            u["MaxAltitude"] = max(u["MaxAltitude"], row.get("Altitude", -1e9))
            for c in ("Name", "Pilot", "ModeS"):
                if row.get(c):
                    u[c] = row[c]

    def ai_event(self, t: float, row: dict, event: str, detail: str, frm: str = "", to: str = "",
                 cause: str = "") -> None:
        ev = {"Time": t, "Object": row["Object"], "Event": event, "Detail": detail, "From": frm, "To": to,
              "Cause": cause, "Recording": self.recording, "Inferred": "", "Slot": row.get("Slot")}
        for c in ("X", "Y", "Altitude", "Latitude", "Longitude", "Heading", "Pitch", "Roll", "Name", "Pilot", "Type",
                  "ModeS", "Coalition"):
            ev[c] = row.get(c)
        self.table.add(ev)

    def spawn(self, t: float, slot: int, obj: str, row: dict) -> None:
        self.ai.objects[slot] = obj
        self.ai.born[obj] += 1
        if obj in self.units and self.ai.born[obj] > 1:
            pass
        self.units.setdefault(obj, {"Object": obj, "Kind": "other aircraft", "Spawn": t, "Rows": 0,
                                    "MaxAltitude": -1e9, "Slot": slot, "Takeoffs": 0, "Landings": 0})
        self.ai_event(t, row, "spawn", f"listed in TCAS slot {slot}")

    def despawn(self, t: float, slot: int, why: str) -> None:
        obj = self.ai.objects.pop(slot, None)
        last = self.ai.last.pop(slot, None)
        if obj is None:
            return
        row = dict(last or {"Object": obj})
        row["Object"] = obj
        self.ai_event(t, row, "despawn", why)
        if obj in self.units:
            self.units[obj]["Despawn"] = t

    def ai_changes(self, t: float, slot: int, obj: str, prev: dict, row: dict) -> None:
        if not prev:
            return
        og0, og1 = prev.get("OnGround", math.nan), row.get("OnGround", math.nan)
        if math.isfinite(og0) and math.isfinite(og1) and og0 != og1:
            if og1 >= 0.5:
                self.units[obj]["Landings"] += 1
                vs = row.get("VerticalSpeed", math.nan)
                self.ai_event(t, row, "landing", f"touchdown {vs:.2f} m/s" if math.isfinite(vs) else "touchdown")
            else:
                self.units[obj]["Takeoffs"] += 1
                self.ai_event(t, row, "takeoff", "left the ground")
        for c in AI_CLASS:
            a, b = _class(prev.get(c, math.nan)), _class(row.get(c, math.nan))
            if a and b and a != b:
                self.ai_event(t, row, "state", f"{c} {b}", a, b)
        for c in AI_DISCRETE:
            a, b = prev.get(c, math.nan), row.get(c, math.nan)
            if math.isfinite(a) and math.isfinite(b) and a != b:
                fmt = {"SsrMode": SSR, "Threat": THREAT, "TeamStatus": TEAM}.get(c)
                fa = fmt.get(int(a), f"{a:g}") if fmt else f"{a:g}"
                fb = fmt.get(int(b), f"{b:g}") if fmt else f"{b:g}"
                self.ai_event(t, row, "state", f"{c} {fb}", fa, fb)
        for c in list(self.ai.strings):
            if prev.get(c) != row.get(c) and prev.get(c) is not None:
                self.ai_event(t, row, "state", f"{c} {row.get(c)}", prev.get(c) or "", row.get(c) or "")

    # ------------------------------------------------------------ the files

    def write(self, work: Path, stem_tmp: str) -> Path:
        info, plan = self.info, self.plan
        started = info["start"]
        own = self.units.get("own", {})
        acf_icao = self.store.string("sim/aircraft/view/acf_ICAO")
        lat, lon = info["first_fix"][0], info["first_fix"][1]
        airport = None
        if self.airport_list is None and self.install is not None:
            self.airport_list = apt.load(apt.meta_file(self.install))
        if self.airport_list:
            airport = apt.nearest(self.airport_list, lat, lon)
        map_id = airport[0] if airport else match_name.UNKNOWN_MAP
        multi = self.store.get("sim/network/dataout/is_multiplayer_session")
        mtype = "Single-Player" if not (math.isfinite(multi) and multi >= 0.5) else match_name.UNKNOWN_TYPE
        source = time.strftime("%H%M%S", time.localtime(started)) + (f"-{acf_icao}" if acf_icao else "")
        name = match_name.Name(map=match_name.map_name("xplane", map_id), mode="Flight", type=mtype,
                               id=match_name.match_id("xplane", source, started))
        stem = str(name)
        self.table_rows = self.table.close()
        # rename the files written so far to the match's name
        for p in list(work.glob(glob_escape(stem_tmp) + ".*")):
            p.replace(work / (stem + p.name[len(stem_tmp):]))

        rates = self.rates()
        cost = self.cost_summary()
        coverage = self.coverage()
        n_rows = self.table_rows
        simtable.write_events(work, stem, self.events_rows)
        units = []
        for u in self.units.values():
            u = dict(u)
            if u.get("MaxAltitude", 0) <= -1e8:
                u["MaxAltitude"] = None
            units.append(u)
        simtable.write_side(work, stem, "units", units)
        simtable.write_side(work, stem, "strings", self.key_rows())
        doc = {
            "format": "heat3d-sim-recording", "version": 1, "game": "xplane", "sim": "X-Plane",
            "map": name.map, "airport": ({"icao": airport[0], "region": airport[1], "distance_m": round(airport[2])}
                                         if airport else None),
            "mission": None, "mode": name.mode, "type": name.type,
            "started": time.strftime("%Y-%m-%dT%H:%M:%S%z", time.localtime(started)), "started_unix": started,
            "ended_unix": info["end"], "duration_s": round(info["end"] - started, 3),
            "aircraft": {"name": own.get("Name", ""), "icao": acf_icao, "tail": own.get("Pilot", ""),
                         "author": self.store.string("sim/aircraft/view/acf_author"),
                         "path": self.store.string("sim/aircraft/view/acf_relative_path"),
                         "livery": self.store.string("sim/aircraft/view/acf_livery_path")},
            "players": [{"object": "own", "name": own.get("Pilot", ""), "aircraft": own.get("Name", "")}],
            "other_aircraft": len([u for u in self.units if u != "own"]),
            "geo": {**self.geo, "projection": "tangent-plane", "origin": "first fix rounded to whole degrees"},
            "rates": rates, "recorder_cost": cost, "coverage": coverage,
            "rows": {"table": n_rows, **dict(self.writers.counts)},
            "capture": {"file": self.path.name, "records": dict(info["records"]), "udp_bytes": info["udp_bytes"]},
            "web_api": info["web"],
            "converter": {"name": "heat3d-xplane", "version": __version__},
        }
        simtable.write_match(work, stem, doc)
        info_doc = {"game": "xplane", "source": self.path.name,
                    "converter": {"name": "heat3d-xplane", "version": __version__}, "match": stem, "map": name.map,
                    "mode": name.mode, "started": doc["started"]}
        path = simtable.finish(work, stem, info_doc, name, self.game_out)
        shutil.rmtree(work, ignore_errors=True)
        self.log(f"written: {path}")
        return path

    def table_schema(self) -> simtable.Schema:
        s = simtable.Schema()
        num = (set(OWN) | set(OWN_ARRAYS) | set(RPOS_COLS) | set(self.ai.cols) | set(LIGHTS)
               | {"AGL", "Health", "FailedSystems", "Slot", "TAS"})
        text = (set(OWN_STRINGS) | set(self.ai.strings)
                | {"Squawk", "Failed", "ModeS", "ThreatName", "From", "To", "Cause", "Dataref"})
        for c in sorted(num):
            s.kind.setdefault(c, "num")
        for c in sorted(text):
            s.kind[c] = "text"
        return s

    def footer(self) -> dict:
        info = self.info
        return {"sim": "X-Plane", "game": "xplane", "recorder": "heat3d-xplane", "converter_version": __version__,
                "rates": self.rates(), "cost": self.cost_summary(),
                "datarefs_txt": info["plan"].get("recorder", {}).get("datarefs_txt"),
                "recorder_version": info["plan"].get("recorder", {}).get("version"),
                "web": info["web"], "geo": self.geo,
                "events_exact": "arrival time of the first answer showing the change (at most one frame of the "
                                "tier's rate late)"}

    def key_rows(self) -> list[dict]:
        plan = self.plan
        rows = []
        for d, k0 in zip(plan.refs, plan.first_key):
            rows.append({"Key": k0, "Length": d.length, "Dataref": d.name, "Type": d.base,
                         "Dims": "x".join(str(x) for x in d.dims), "Units": d.units, "Tier": d.tier,
                         "Route": plan.route.get(d.tier, ""), "Writable": int(d.writable), "Replaced": int(d.replaced),
                         "Source": "DataRefs.txt", "Description": d.desc})
        for name, (k0, n) in self.store.dyn.items():
            rows.append({"Key": k0, "Length": n, "Dataref": name, "Type": self.store.dyn_type.get(name, ""),
                         "Dims": "", "Units": "", "Tier": "plugin", "Route": "web", "Writable": None, "Replaced": 0,
                         "Source": "Web API (not in DataRefs.txt)", "Description": ""})
        return rows

    def rates(self) -> dict:
        plan_doc = self.info["plan"]
        out = {"requested": plan_doc.get("hz"), "auto": plan_doc.get("auto"), "route": plan_doc.get("route"),
               "rpos_hz": plan_doc.get("hz", {}).get("own"), "web_hz": 10, "decisions": [], "final": None}
        for t, n in self.info["notes"]:
            if n.get("what") == "rate":
                out["decisions"].append(n)
            elif n.get("what") == "subscribed":
                out["final"] = n.get("hz")
        return out

    def cost_summary(self) -> dict:
        costs = self.info["costs"]
        base = next((n.get("frame_period_s") for _t, n in self.info["notes"] if n.get("what") == "baseline"), None)
        if not costs:
            return {"samples": 0, "baseline_frame_period_s": base}
        def med(k):
            v = sorted(c[k] for c in costs if c.get(k) is not None)
            return v[len(v) // 2] if v else None
        return {"samples": len(costs), "cpu_share_median": med("cpu_share"),
                "udp_packets_per_s_median": med("udp_packets_per_s"), "udp_values_per_s_median": med("udp_values_per_s"),
                "udp_bytes_per_s_median": med("udp_bytes_per_s"), "handle_us_p99_median": med("handle_us_p99"),
                "sim_frame_period_s_median": med("sim_frame_period_s_median"), "baseline_frame_period_s": base}

    def coverage(self) -> dict:
        plan = self.plan
        el = defaultdict(int)
        refs = defaultdict(int)
        for d in plan.refs:
            refs[d.tier] += 1
            el[d.tier] += d.length
        got = self.writers.counts
        return {"datarefs_txt": {"datarefs": len(plan.refs), "elements": plan.n_keys, "by_tier_datarefs": dict(refs),
                                 "by_tier_elements": dict(el)},
                "routes": plan.route,
                "web_only_datarefs_seen": len(self.store.dyn),
                "other_aircraft_lives": len([u for u in self.units if u != "own"]),
                "rows": dict(got)}


def glob_escape(s: str) -> str:
    import glob

    return glob.escape(s)


def convert(path: Path, out: Path, install: Path | None = None, log=print, raw: bool = True,
            airport_list=None) -> Path | None:
    return Converter(path, out, install, log, raw, airport_list).run()
