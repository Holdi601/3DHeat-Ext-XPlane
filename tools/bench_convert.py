"""
Size and speed of a recording at the full default rates, with made-up values: builds a capture as the recorder would
receive it from X-Plane (every UDP element of the plan at its tier's rate, RPOS at the own rate), then converts it.

    python tools/bench_convert.py [--xplane <X-Plane 12 folder>] [--seconds 20] [--work H:/temp/x]

Without --xplane it uses the tests' small DataRefs.txt. Prints capture MB/min, convert seconds per recorded
second, .3dheat MB/min. Fails (exit 1) when converting is slower than `--max-ratio` x real time.
"""

from __future__ import annotations

import argparse
import json
import sys
import time
from pathlib import Path

import numpy as np

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "tests"))

from heat3d_ext_xplane import capture, config, convert, datarefs as dr, plan as plan_mod, protocol  # noqa: E402


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--xplane")
    ap.add_argument("--seconds", type=float, default=20)
    ap.add_argument("--work", default="bench-work")
    ap.add_argument("--max-ratio", type=float, default=1.0)
    a = ap.parse_args()
    work = Path(a.work)
    work.mkdir(parents=True, exist_ok=True)
    if a.xplane:
        header, refs = dr.load(Path(a.xplane))
    else:
        import synth

        header, refs = synth.refs()
    cfg = json.loads(json.dumps(config.DEFAULTS))
    cfg["route"] = "udp"
    plan = plan_mod.make(refs, cfg, web=False)
    tiers = {t: np.array([k for k, _ in plan.udp_elements(t)], dtype=np.int32) for t in ("own", "ai", "state", "slow")}
    print({t: len(v) for t, v in tiers.items()}, plan.hz)
    cap = work / "bench.xpcap"
    cap.unlink(missing_ok=True)
    w = capture.CaptureWriter(cap)
    t0 = time.time()
    w.add_json(capture.PLAN, t0, {**plan.doc(), "recorder": {"name": "bench", "datarefs_txt": header}})
    rng = np.random.default_rng(1)
    vals = rng.random(plan.n_keys + 1).astype(np.float32)
    fps = 60
    frames = int(a.seconds * fps)
    for f in range(frames):
        t = t0 + f / fps
        vals[tiers["own"]] += 0.001
        for tier, keys in tiers.items():
            hz = plan.hz[tier]
            if keys.size and f % max(1, fps // hz) == 0:
                pairs = np.empty(keys.size, dtype=protocol.PAIR)
                pairs["i"], pairs["v"] = keys, vals[keys]
                for k in range(0, keys.size, protocol.MAX_PAIRS):
                    w.add(capture.UDP, t, b"RREF," + pairs[k:k + protocol.MAX_PAIRS].tobytes())
        w.add(capture.UDP, t, protocol.encode_rpos_answer(lat=47.45 + f * 1e-6, lon=-122.31, ele=200))
        w.tick()
    w.close()
    mb = cap.stat().st_size / 1e6
    c0 = time.perf_counter()
    out = convert.convert(cap, work / "out", None, log=lambda s: None, airport_list=[])
    took = time.perf_counter() - c0
    size = out.stat().st_size / 1e6 if out else 0
    ratio = took / a.seconds
    print(f"capture {mb / a.seconds * 60:.1f} MB/min, .3dheat {size / a.seconds * 60:.1f} MB/min, "
          f"convert {ratio:.2f} s per recorded s")
    return 0 if ratio <= a.max_ratio else 1


if __name__ == "__main__":
    raise SystemExit(main())
