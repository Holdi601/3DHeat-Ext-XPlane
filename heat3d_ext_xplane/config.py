"""
The recorder's settings: `%LOCALAPPDATA%\\3DHeat\\recorders\\xplane\\config.json` (written with the defaults on the
first run; edit it, or pass the same settings on the command line / in the app).

    rates      per tier: "auto" (default: start at the highest rate and step down while X-Plane's frame time grows,
               see recorder.Governor) or a number of times a second (60, 50, 30, 20, 10, 5, 2, 1)
    route      "auto": the Web API (X-Plane 12.1.1+) carries the state and slow tiers when it answers, UDP the rest;
               "udp": everything over UDP RREF; "web": state/slow/plugin datarefs over the Web API only
    commands   record which X-Plane commands are active (pilot inputs, key presses) over the Web API
    keep_captures  keep the raw capture after it was converted (its every byte is inside the .3dheat already)
"""

from __future__ import annotations

import json
from pathlib import Path

from .app import paths

RATE_CHOICES = ("auto", "60", "50", "30", "20", "10", "5", "2", "1")
#: Where "auto" starts (and its ceiling): own aircraft at frame rate, other aircraft, systems, configuration.
AUTO_START = {"own": 60, "ai": 20, "state": 10, "slow": 1}
STEPS = (60, 50, 30, 20, 10, 5, 2, 1)
#: The Web API pushes changes at a fixed 10 Hz.
WEB_HZ = 10

DEFAULTS = {
    "host": "127.0.0.1",
    "port": 49000,
    "web_port": 8086,
    "listen_port": 0,  # 0: an ephemeral port (the last run's if free); never an X-Plane port
    "rates": {"own": "auto", "ai": "auto", "state": "auto", "slow": "auto"},
    "route": "auto",
    "commands": True,
    "rare_every_s": 60,
    "quiet_end_s": 30,
    "keep_captures": False,
    "xplane": "",
}


def folder() -> Path:
    return paths.data_dir() / "recorders" / "xplane"


def config_file() -> Path:
    return folder() / "config.json"


def captures_dir() -> Path:
    return folder() / "captures"


def default_out() -> Path:
    """Where converted flights go: the 3DHeat library's own folder for the game (it lists them by itself)."""
    return paths.converted_dir("xplane")


def load(path: Path | None = None, write_default: bool = True) -> dict:
    f = path or config_file()
    cfg = json.loads(json.dumps(DEFAULTS))
    try:
        got = json.loads(f.read_text(encoding="utf-8"))
        if isinstance(got, dict):
            for k, v in got.items():
                if k == "rates" and isinstance(v, dict):
                    cfg["rates"].update({t: str(r) for t, r in v.items() if t in cfg["rates"]})
                elif k in cfg:
                    cfg[k] = v
    except (OSError, ValueError):
        if write_default:
            try:
                f.parent.mkdir(parents=True, exist_ok=True)
                f.write_text(json.dumps(DEFAULTS, indent=1), encoding="utf-8")
            except OSError:
                pass
    return cfg


def rate_of(cfg: dict, tier: str) -> tuple[int, bool]:
    """(times a second, chosen automatically?) for one tier."""
    v = str(cfg.get("rates", {}).get(tier, "auto")).strip().lower()
    if v in ("", "auto"):
        return AUTO_START[tier], True
    try:
        return max(1, min(int(float(v)), 200)), False
    except ValueError:
        return AUTO_START[tier], True


def step_down(hz: int) -> int:
    """The next lower rate of the steps (1 stays 1)."""
    for s in STEPS:
        if s < hz:
            return s
    return 1
