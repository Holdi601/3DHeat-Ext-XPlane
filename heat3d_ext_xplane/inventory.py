"""
What X-Plane exposes and what the recorder takes of it (`heat3d-xplane inventory`): counts from the install's own
DataRefs.txt by type, group and tier, the routes and rates the plan gives each tier, and the coverage table
"exposed vs recorded" with the reason for every gap. With X-Plane running and its Web API on, the live dataref and
command lists are counted too (plugins' and the aircraft's own datarefs are not in DataRefs.txt).
"""

from __future__ import annotations

import json
from collections import Counter

from . import config, datarefs as dr, plan as plan_mod

GAPS = [
    ("Every dataref in DataRefs.txt, every array element", "yes",
     "UDP RREF per element (own/ai tiers always; state/slow when the Web API is off), else Web API whole values"),
    ("Doubles (lat/lon, local x/y/z, ...)", "yes",
     "RREF sends 32-bit floats (about 1 m at 180 deg); RPOS gives the own position as doubles; the Web API "
     "sends state/slow doubles whole"),
    ("byte[] strings (tail number, ICAO type, flight id, aircraft name, FMS CDU lines)", "yes",
     "RREF one byte per index; the Web API sends them whole (base64)"),
    ("byte[] of unknown length (acf path, command line, FMS CDU lines)", "yes",
     "whole over the Web API; over UDP the first 256 bytes"),
    ("Livery path (X-Plane marks it slow to read)", "Web API only, every 60 s",
     "never read per byte over UDP, to spare the sim"),
    ("Airfoil polar tables sim/airfoils/* (484,512 values)", "Web API only, once a flight",
     "static tables; reading them per element 1x a second would cost X-Plane a lot for no change"),
    ("Datarefs of plugins and third-party aircraft (not in DataRefs.txt)", "Web API only (10 Hz on change)",
     "RREF needs the name and array size up front; the Web API lists them with their type"),
    ("Other aircraft: TCAS targets 1-63, multiplayer planes 1-19", "yes, whole life",
     "slot 0 is the own aircraft; X-Plane lists AI, multiplayer and plugin traffic it knows, no radius limit"),
    ("AI flight phase, AI intent, AI route/flight plan, AI damage/health", "no",
     "not exposed by any dataref, the UDP interface or the Web API (only a plugin could read XPLMInstance-level "
     "data X-Plane gives plugins, and X-Plane gives none of these either)"),
    ("Own FMS flight plan entries", "partly",
     "the datarefs that exist (GPS destination, FMS CDU text lines, nav ids) are recorded; the plan's legs need "
     "the plugin SDK's XPLMGetFMSEntryInfo (follow-up plugin)"),
    ("Commands (pilot inputs, key presses)", "Web API only",
     "command_subscribe_is_active: begin/end of every command with its time"),
    ("Damage per part", "partly",
     "X-Plane has no damage model per part: failures (805 rel_* datarefs incl. gear collapse, bird strike, fire), "
     "crash flag, engine health, fire per engine, icing per surface, over-G/Vne flags are all recorded"),
    ("Weather", "yes", "sim/weather/aircraft/* and region/* (state tier), RADR weather radar not requested"),
    ("Weather radar (RADR) and FLIR", "no", "RADR samples clouds around the aircraft for a radar display; FLIR is "
     "decommissioned in X-Plane 12"),
    ("The DATA output screen (DSEL/DATA)", "no", "it repeats datarefs that are recorded anyway"),
]

TACVIEW = [
    ("Own position and attitude", "yes (RPOS, double)", "yes (RPOS at the own rate + every flightmodel dataref)"),
    ("Other aircraft (AI, multiplayer)", "some exporters", "every TCAS/multiplayer slot, all their values"),
    ("IAS/TAS/Mach/AOA/AOS/AGL/g/throttle/fuel/flaps/gear", "yes", "yes, same ACMI names"),
    ("Engines per engine (RPM, N1, N2, EGT, ITT, fuel flow, oil, fire, health)", "no", "yes"),
    ("Failures with cause (805 failure datarefs, armed modes)", "no", "yes: failure/repaired/armed events"),
    ("Crash, fire, over-G/Vne, stall warning", "partly", "yes, events with time and context"),
    ("Cockpit: switches, lights, radios, autopilot, annunciators", "no", "yes (state events + props)"),
    ("Transponder, mode S id, flight id of every aircraft", "no", "yes"),
    ("TCAS threat level / advisories", "no", "yes"),
    ("Weather at the aircraft and aloft", "no", "yes"),
    ("Pilot inputs (yoke, pedals, joystick axes, commands)", "no", "yes"),
    ("Weapons in flight", "n/a", "yes (sim/weapons, own aircraft)"),
    ("Plugin / third-party aircraft datarefs", "no", "yes (Web API)"),
    ("Recorder cost and rates in the file", "no", "yes"),
    ("Every received datagram kept raw", "no", "yes"),
]


def build(install=None, web: bool = True) -> dict:
    install = install or dr.find_install()
    doc: dict = {"install": str(install) if install else None}
    if install is None:
        doc["error"] = "X-Plane 12 not found"
        return doc
    header, refs = dr.load(install)
    c = dr.counts(refs)
    groups = Counter()
    group_el = Counter()
    for d in refs:
        g = "/".join(d.name.split("/")[:2])
        groups[g] += 1
        group_el[g] += d.length
    cfg = config.load(write_default=False)
    live = None
    if web:
        from .webapi import ReadOnlyWeb

        api = ReadOnlyWeb(cfg.get("host", "127.0.0.1"), int(cfg.get("web_port", 8086)), timeout=2.0)
        try:
            caps = api.capabilities()
            listed = api.datarefs()
            names = {d["name"] for d in listed}
            known = {d.name for d in refs}
            types = Counter(d.get("value_type") for d in listed)
            try:
                commands = len(api.commands())
            except (OSError, ValueError):
                commands = None
            live = {"capabilities": caps, "datarefs": len(listed), "not_in_datarefs_txt": len(names - known),
                    "in_txt_not_live": len(known - names), "value_types": dict(types), "commands": commands}
        except (OSError, ValueError) as e:
            live = {"error": str(e)[:200]}
    p = plan_mod.make(refs, cfg, bool(live and "error" not in live))
    udp = {t: len(p.udp_elements(t)) for t in ("own", "ai", "state", "slow")}
    doc.update({
        "datarefs_txt": header, "datarefs": c.datarefs, "elements": c.elements, "by_type": c.by_type,
        "by_tier_datarefs": c.by_tier, "by_tier_elements": c.by_tier_elements, "writable": c.writable,
        "replaced": c.replaced, "unknown_length": c.unknown_length, "groups": dict(groups.most_common()),
        "group_elements": dict(group_el.most_common()), "routes": p.route, "hz": p.hz, "udp_elements": udp,
        "udp_values_per_s": sum(udp[t] * p.hz[t] for t in udp), "web_api": live,
        "commands_txt": _count_commands(install),
    })
    return doc


def _count_commands(install) -> int | None:
    f = install / "Resources" / "plugins" / "Commands.txt"
    try:
        return sum(1 for ln in f.read_text(encoding="utf-8", errors="replace").splitlines() if ln.strip())
    except OSError:
        return None


def markdown(doc: dict) -> str:
    if doc.get("error"):
        return f"inventory: {doc['error']}"
    out = [f"X-Plane install: {doc['install']}", f"DataRefs.txt: {doc['datarefs_txt']}", "",
           f"datarefs {doc['datarefs']}, elements {doc['elements']} (writable {doc['writable']}, replaced "
           f"{doc['replaced']}, byte[] of unknown length {doc['unknown_length']}); commands in Commands.txt "
           f"{doc['commands_txt']}", "", "| type | datarefs |", "|---|---|"]
    out += [f"| {k} | {v} |" for k, v in sorted(doc["by_type"].items())]
    out += ["", "| tier | datarefs | elements | route | rate (Hz) | over UDP |", "|---|---|---|---|---|---|"]
    for t in dr.TIERS:
        out.append(f"| {t} | {doc['by_tier_datarefs'].get(t, 0)} | {doc['by_tier_elements'].get(t, 0)} | "
                   f"{doc['routes'].get(t, '')} | {doc['hz'].get(t, 'once' if t == 'snapshot' else 'every 60 s')} | "
                   f"{doc['udp_elements'].get(t, 0)} |")
    out += ["", f"UDP values a second at these rates: {doc['udp_values_per_s']:,}", ""]
    w = doc.get("web_api")
    out.append("Web API: " + (json.dumps(w) if w else "not asked"))
    out += ["", "| group | datarefs | elements |", "|---|---|---|"]
    out += [f"| {g} | {n} | {doc['group_elements'][g]} |" for g, n in doc["groups"].items()]
    out += ["", "Coverage: exposed vs recorded", "", "| exposed | recorded | reason / route |", "|---|---|---|"]
    out += [f"| {a} | {b} | {c} |" for a, b, c in GAPS]
    out += ["", "Tacview vs ours", "", "| what | Tacview | ours |", "|---|---|---|"]
    out += [f"| {a} | {b} | {c} |" for a, b, c in TACVIEW]
    return "\n".join(out)
