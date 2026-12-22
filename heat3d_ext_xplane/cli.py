"""
heat3d-xplane: a read-only flight recorder for X-Plane 12 (docs/recorder.md).

    heat3d-xplane record [--watch] [-o OUT] [--own-hz R] [--ai-hz R] [--state-hz R] [--slow-hz R] [--route R]
    heat3d-xplane convert [CAPTURE ...] [--all] [-o OUT] [--no-raw]
    heat3d-xplane watch [-o OUT] [--once]
    heat3d-xplane inventory [--json] [--no-web] [--xplane PATH]
    heat3d-xplane status [--json]

Rates: "auto" (default) or 60, 50, 30, 20, 10, 5, 2, 1 times a second; the settings file is
%LOCALAPPDATA%\\3DHeat\\recorders\\xplane\\config.json and the options here override it for one run.
"""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

from . import __version__, config, datarefs as dr


def _install(a, cfg) -> Path | None:
    return dr.find_install(a.xplane or cfg.get("xplane") or None)


def _rates(a, cfg: dict) -> dict:
    for tier in ("own", "ai", "state", "slow"):
        v = getattr(a, f"{tier}_hz", None)
        if v:
            if v not in config.RATE_CHOICES:
                raise SystemExit(f"--{tier}-hz: one of {', '.join(config.RATE_CHOICES)}")
            cfg["rates"][tier] = v
    if getattr(a, "route", None):
        cfg["route"] = a.route
    return cfg


def cmd_record(a) -> int:
    from .recorder import Recorder, self_command, spawn_convert  # noqa: F401

    cfg = _rates(a, config.load())
    install = _install(a, cfg)
    if install is None:
        print("X-Plane 12 not found: pass --xplane <folder> (the folder with X-Plane.exe)", file=sys.stderr)
        return 2
    header, refs = dr.load(install)
    folder = config.captures_dir()
    folder.mkdir(parents=True, exist_ok=True)
    out = Path(a.out) if a.out else config.default_out()
    if a.watch:
        import subprocess

        flags = getattr(subprocess, "CREATE_NO_WINDOW", 0) | getattr(subprocess, "BELOW_NORMAL_PRIORITY_CLASS", 0)
        try:  # flights a stopped recorder left behind
            subprocess.Popen([*self_command(), "watch", "--once", "-o", str(out)], creationflags=flags,
                             stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, stdin=subprocess.DEVNULL)
        except OSError:
            pass
    print(f"heat3d-xplane {__version__}: X-Plane at {install}; {len(refs)} datarefs in DataRefs.txt", flush=True)
    print("X-Plane 12 needs Settings > Network > 'Accept incoming connections' on.", flush=True)
    rec = Recorder(cfg, refs, folder, out=out, watch=a.watch, header=header,
                   log=lambda s: print(s, flush=True))
    print(f"rates (Hz): {rec.plan.hz} auto: {rec.plan.auto}; routes: {rec.plan.route}", flush=True)
    rec.run(seconds=a.seconds)
    return 0


def cmd_convert(a) -> int:
    from . import watch

    cfg = config.load()
    install = _install(a, cfg)
    out = Path(a.out) if a.out else config.default_out()
    if a.all:
        paths = watch.pending(config.captures_dir())
    elif a.captures:
        paths = [Path(p) for p in a.captures]
    else:
        found = sorted(config.captures_dir().glob("*.xpcap"), key=lambda p: p.stat().st_mtime)
        found = [p for p in found if watch.finished(p)]
        paths = found[-1:]
    if not paths:
        print("no finished X-Plane recording found")
        return 1
    bad = 0
    for p in paths:
        if a.no_raw:
            from .convert import convert

            r = convert(p, out, install, raw=False)
        else:
            r = watch.convert_one(p, out, install, cfg)
        bad += r is None
    return 1 if bad == len(paths) else 0


def cmd_watch(a) -> int:
    from . import watch

    cfg = config.load()
    out = Path(a.out) if a.out else config.default_out()
    n = watch.run(config.captures_dir(), out, _install(a, cfg), cfg, once=a.once)
    if a.once:
        print(f"{n} flight(s) converted")
    return 0


def cmd_inventory(a) -> int:
    from . import inventory

    cfg = config.load(write_default=False)
    doc = inventory.build(_install(a, cfg), web=not a.no_web)
    print(json.dumps(doc, indent=1) if a.json else inventory.markdown(doc))
    return 0 if not doc.get("error") else 1


def cmd_status(a) -> int:
    import socket
    import time

    from . import protocol, webapi

    cfg = config.load(write_default=False)
    install = _install(a, cfg)
    doc = {"install": str(install) if install else None, "version": dr.version(install) if install else None,
           "datarefs_txt": bool(install and dr.datarefs_file(install).is_file()), "config": str(config.config_file()),
           "captures": str(config.captures_dir()), "rates": cfg.get("rates"), "route": cfg.get("route")}
    # UDP: ask for one value once a second, wait up to 2 s, then stop it again (read-only)
    try:
        sock = protocol.ReadOnlySocket(cfg.get("host", "127.0.0.1"), int(cfg.get("port", 49000)))
        sock.send(protocol.rref_request(1, 1, "sim/time/total_running_time_sec"))
        end, got = time.monotonic() + 2.0, []
        while time.monotonic() < end and not got:
            time.sleep(0.05)
            got = sock.recv_all()
        sock.send(protocol.rref_request(0, 1, "sim/time/total_running_time_sec"))
        sock.close()
        doc["udp_answers"] = bool(got)
    except (OSError, socket.error) as e:
        doc["udp_answers"] = False
        doc["udp_error"] = str(e)
    try:
        doc["web_api"] = webapi.ReadOnlyWeb(cfg.get("host", "127.0.0.1"), int(cfg.get("web_port", 8086)),
                                            timeout=2.0).capabilities()
    except (OSError, ValueError) as e:
        doc["web_api"] = None
        doc["web_api_error"] = str(e)[:200]
    caps = sorted(config.captures_dir().glob("*.xpcap")) if config.captures_dir().is_dir() else []
    doc["captures_waiting"] = len(caps)
    if a.json:
        print(json.dumps(doc, indent=1))
        return 0
    print(f"X-Plane 12: {doc['install'] or 'not found'} ({doc['version'] or '?'})")
    print(f"DataRefs.txt: {'found' if doc['datarefs_txt'] else 'missing'}")
    print("UDP (port 49000): " + ("X-Plane answers" if doc["udp_answers"] else
          "no answer - is X-Plane running with Settings > Network > 'Accept incoming connections' on?"))
    print("Web API (port 8086): " + (f"answers, {doc['web_api'].get('x-plane', {}).get('version', '')}"
                                     if doc["web_api"] else "no answer (needs X-Plane 12.1.1+, incoming traffic on)"))
    print(f"settings: {doc['config']}  rates {doc['rates']}  route {doc['route']}")
    print(f"captures not yet converted: {doc['captures_waiting']} in {doc['captures']}")
    return 0


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(prog="heat3d-xplane", description="Read-only X-Plane 12 flight recorder for 3DHeat")
    ap.add_argument("--version", action="version", version=f"heat3d-xplane {__version__}")
    sub = ap.add_subparsers(dest="cmd", required=True)

    def common(p):
        p.add_argument("--xplane", help="X-Plane 12 folder (found by itself when not given)")

    r = sub.add_parser("record", help="record flights while X-Plane runs")
    common(r)
    r.add_argument("-o", "--out", help="where the .3dheat files go (default %%LOCALAPPDATA%%\\3DHeat\\recordings)")
    r.add_argument("--watch", action="store_true", help="convert each flight when it ends")
    for tier, what in (("own", "your aircraft"), ("ai", "other aircraft"), ("state", "systems, cockpit, weather"),
                       ("slow", "configuration")):
        r.add_argument(f"--{tier}-hz", help=f"rate for {what}: auto or 60/50/30/20/10/5/2/1")
    r.add_argument("--route", choices=("auto", "udp", "web"))
    r.add_argument("--seconds", type=float, help="stop after this long (tests)")
    r.set_defaults(func=cmd_record)

    c = sub.add_parser("convert", help="turn recorded flights into .3dheat files")
    common(c)
    c.add_argument("captures", nargs="*")
    c.add_argument("--all", action="store_true", help="every finished capture not converted yet")
    c.add_argument("-o", "--out")
    c.add_argument("--no-raw", action="store_true", help="leave the raw member out (smaller file)")
    c.set_defaults(func=cmd_convert)

    w = sub.add_parser("watch", help="convert finished flights as they appear")
    common(w)
    w.add_argument("-o", "--out")
    w.add_argument("--once", action="store_true")
    w.set_defaults(func=cmd_watch)

    i = sub.add_parser("inventory", help="what X-Plane exposes and what is recorded")
    common(i)
    i.add_argument("--json", action="store_true")
    i.add_argument("--no-web", action="store_true", help="do not ask a running X-Plane's Web API")
    i.set_defaults(func=cmd_inventory)

    s = sub.add_parser("status", help="is X-Plane ready for recording?")
    common(s)
    s.add_argument("--json", action="store_true")
    s.set_defaults(func=cmd_status)

    a = ap.parse_args(argv)
    return int(a.func(a) or 0)


if __name__ == "__main__":
    raise SystemExit(main())
