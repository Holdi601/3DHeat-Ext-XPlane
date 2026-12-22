"""
The standalone app's description of this tool (app/spec.py): X-Plane 12 as the game, no maps, and the flight
recorder's tasks (record in the tray, convert, status, inventory) with the tick rates as choices.
`python -m heat3d_ext_xplane.standalone_spec` (or `heat3d-xplane-app`) runs the window.
"""

from __future__ import annotations

from pathlib import Path

from . import __version__
from .app.spec import Check, GameSpec, Input, Spec, Task

TOOL = "heat3d-xplane"

RATES = [("auto", "As fast as X-Plane allows (best)"), ("60", "60 a second"), ("50", "50 a second"),
         ("30", "30 a second"), ("20", "20 a second"), ("10", "10 a second"), ("5", "5 a second"),
         ("2", "2 a second"), ("1", "once a second")]


def _find(given: str | None) -> Path | None:
    from .datarefs import find_install

    return find_install(given)


def _build(install: Path) -> str | None:
    from .datarefs import version

    return version(install)


def _running(install: Path) -> bool:
    return False  # recording runs beside X-Plane: never wait for it to close


def _recordings(_levels: Path) -> str:
    from .config import default_out

    return str(default_out())


def _checks(found: dict, levels: Path) -> list[Check]:
    xp = found.get("xplane")
    if xp is None:
        return []
    from .datarefs import datarefs_file

    ok = datarefs_file(xp).is_file()
    return [
        Check("datarefs", "X-Plane's list of values (DataRefs.txt)", ok,
              "found" if ok else "Resources/plugins/DataRefs.txt is missing: repair the X-Plane install"),
        Check("network", "X-Plane lets the recorder ask", True,
              "In X-Plane: Settings > Network > turn on 'Accept incoming connections'."),
    ]


_OUT = Input("out", "Where the recorded flights go", "folder", default=_recordings)


def _rate(key: str, label: str, hint: str) -> Input:
    return Input(key, label, "choice", default="auto", choices=RATES, hint=hint)


TASKS = [
    Task("rec-record", "Record X-Plane flights",
         [_OUT,
          _rate("own", "Your aircraft", "Position, speed, controls, engines. 'As fast as X-Plane allows' slows "
                "down by itself if X-Plane's frame rate would suffer."),
          _rate("ai", "Other aircraft", "Every AI and multiplayer aircraft X-Plane lists."),
          _rate("state", "Systems, cockpit, weather", "Switches, failures, warnings, weather."),
          _rate("slow", "Aircraft settings", "Values that hardly change.")],
         lambda v, levels: [TOOL, "record", "--watch", "-o", v["out"], "--own-hz", v.get("own") or "auto",
                            "--ai-hz", v.get("ai") or "auto", "--state-hz", v.get("state") or "auto",
                            "--slow-hz", v.get("slow") or "auto"],
         help="listens while you fly; each flight becomes one file when it ends. In X-Plane turn on "
              "Settings > Network > 'Accept incoming connections'.",
         kind="live", action="Start recording"),
    Task("rec-convert", "Convert the last X-Plane flight", [_OUT],
         lambda v, levels: [TOOL, "convert", "-o", v["out"]],
         help="the newest flight that was recorded", action="Convert"),
    Task("rec-convert-all", "Convert every recorded flight", [_OUT],
         lambda v, levels: [TOOL, "convert", "--all", "-o", v["out"]],
         help="every flight not converted yet (for example after the computer was switched off)", action="Convert"),
    Task("rec-status", "Is X-Plane ready for recording?", [],
         lambda v, levels: [TOOL, "status"], kind="quick", action="Check"),
    Task("rec-inventory", "What X-Plane shares", [],
         lambda v, levels: [TOOL, "inventory"], kind="quick", action="Show",
         help="how many values X-Plane has and how the recorder reads them"),
]

SPEC = Spec(
    id="heat3d-xplane",
    name="3DHeat X-Plane",
    repo="Holdi601/3DHeat-Ext-XPlane",
    version=__version__,
    tools={TOOL: "heat3d_ext_xplane.cli:main"},
    default_tool=TOOL,
    description="A flight recorder for X-Plane 12: every value, every other aircraft, failures and events",
    module="heat3d_ext_xplane.standalone_spec",
    games=[GameSpec(key="xplane", label="X-Plane 12", find=_find, subdir="xplane", build=_build,
                    platforms=("windows-x64", "linux-x64"), running=_running)],
    checks=_checks,
    min_free_gb=5.0,
    tasks=TASKS,
    tray=True,
    notice="Not affiliated with or endorsed by Laminar Research.",
)


def run() -> int:
    from .app.entry import main

    return main(SPEC)


if __name__ == "__main__":
    raise SystemExit(run())
