"""
Finished captures, converted by themselves (`heat3d-xplane watch`, and `record --watch` for files a killed recorder
left behind). A capture is finished when no recorder writes it any more: its `.open` marker is gone, or the process
named in the marker has ended. Each capture is converted once (noted in `converted.json`); after a good conversion
the capture is deleted unless `keep_captures` (the .3dheat holds every byte of it in its `raw` member).
"""

from __future__ import annotations

import json
import os
import time
from pathlib import Path

from . import config


def _state_file() -> Path:
    return config.folder() / "converted.json"


def load_done() -> dict:
    try:
        return json.loads(_state_file().read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}


def save_done(doc: dict) -> None:
    f = _state_file()
    f.parent.mkdir(parents=True, exist_ok=True)
    f.write_text(json.dumps(doc, indent=1), encoding="utf-8")


def pid_alive(pid: int) -> bool:
    if pid <= 0:
        return False
    if os.name == "nt":
        import ctypes

        h = ctypes.windll.kernel32.OpenProcess(0x1000, False, pid)  # PROCESS_QUERY_LIMITED_INFORMATION
        if not h:
            return False
        code = ctypes.c_ulong()
        ok = ctypes.windll.kernel32.GetExitCodeProcess(h, ctypes.byref(code))
        ctypes.windll.kernel32.CloseHandle(h)
        return bool(ok) and code.value == 259  # STILL_ACTIVE
    try:
        os.kill(pid, 0)
        return True
    except OSError:
        return False


def finished(path: Path) -> bool:
    marker = path.with_name(path.name + ".open")
    if not marker.exists():
        return True
    try:
        pid = int(marker.read_text(encoding="utf-8").strip() or 0)
    except (OSError, ValueError):
        pid = 0
    if pid and pid_alive(pid) and pid != os.getpid():
        return False
    if pid == os.getpid():
        return False
    return time.time() - path.stat().st_mtime > 5.0


def pending(folder: Path) -> list[Path]:
    done = load_done()
    out = []
    for p in sorted(Path(folder).glob("*.xpcap")):
        key = p.name
        st = p.stat()
        if done.get(key, {}).get("size") == st.st_size:
            continue
        if finished(p):
            out.append(p)
    return out


def convert_one(path: Path, out: Path, install: Path | None, cfg: dict, log=print) -> Path | None:
    from .convert import convert

    done = load_done()
    size = path.stat().st_size
    try:
        result = convert(path, out, install, log=log)
    except Exception as e:  # one broken capture must not stop the others
        log(f"{path.name}: not converted: {type(e).__name__}: {e}")
        done[path.name] = {"size": size, "error": f"{type(e).__name__}: {e}"[:300]}
        save_done(done)
        return None
    done[path.name] = {"size": size, "result": str(result) if result else None}
    save_done(done)
    # converted, or nothing in it to convert (X-Plane never sent a position): the capture goes either way
    if not cfg.get("keep_captures", False):
        try:
            path.unlink()
            path.with_name(path.name + ".open").unlink(missing_ok=True)
        except OSError:
            pass
    return result


def run(folder: Path, out: Path, install: Path | None, cfg: dict, once: bool = False, every_s: float = 10.0,
        log=print) -> int:
    n = 0
    while True:
        for p in pending(folder):
            log(f"converting {p.name}")
            if convert_one(p, out, install, cfg, log) is not None:
                n += 1
        if once:
            return n
        time.sleep(every_s)
