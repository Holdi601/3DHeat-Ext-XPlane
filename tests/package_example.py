"""The made-up example the packed program runs on a clean machine (tools/check_package.py): a recorded flight becomes a match."""

from __future__ import annotations

from pathlib import Path

import synth


def make(folder: Path) -> dict:
    synth.make_install(folder / "game")
    synth.flight_capture(folder / "flight.xpcap", web=True)
    return {"run": [["heat3d-xplane", "inventory", "--no-web", "--xplane", "game"],
                    ["heat3d-xplane", "convert", "flight.xpcap", "--xplane", "game", "-o", "out"]],
            "expect": ["out/xplane/EDDF/*.3dheat"]}
