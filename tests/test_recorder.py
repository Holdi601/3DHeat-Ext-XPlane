"""Synthetic data only: a DataRefs.txt written here, made-up datagrams, a fake X-Plane on localhost."""

from __future__ import annotations

import json
import re
import struct
import zipfile
from pathlib import Path

import pyarrow.parquet as pq
import pytest

import synth
from heat3d_ext_xplane import capture, config, convert, datarefs as dr, plan as plan_mod, protocol, recorder, webapi


# ------------------------------------------------------------------ DataRefs.txt and the plan


def test_parse_types_tiers_and_elements():
    header, refs = synth.refs()
    assert header["build"] == "1210"
    by = {d.name: d for d in refs}
    assert by["sim/flightmodel2/wing/elements/element_AOA_deg"].dims == (32, 10)
    assert by["sim/flightmodel2/wing/elements/element_AOA_deg"].length == 320
    assert by["sim/aircraft/view/acf_livery_path"].dims == (0,)
    assert by["sim/aircraft/view/acf_livery_path"].tier == "rare"  # X-Plane warns: slow to read
    assert by["sim/weather/cloud_type[0]"].elements() == ["sim/weather/cloud_type[0]"]
    assert by["sim/cockpit2/tcas/targets/flight_id"].tier == "ai"
    assert by["sim/multiplayer/position/plane1_lat"].tier == "ai"
    assert by["sim/airfoils/afl_cl"].tier == "snapshot"
    assert by["sim/flightmodel/position/alpha"].tier == "own"
    assert by["sim/weapons/action_mode"].tier == "own" and by["sim/weapons/mis_drag_co"].tier == "slow"
    eng = by["sim/cockpit2/engine/indicators/engine_speed_rpm"]
    assert eng.tier == "own" and eng.split == 8 and eng.tier_at(7) == "own" and eng.tier_at(8) == "state"
    assert by["sim/flightmodel2/wing/elements/element_AOA_deg"].split == 0  # long own arrays at the state rate
    assert by["sim/aircraft/view/acf_ui_name"].tier == "slow"
    assert by["sim/operation/failures/rel_engfai0"].tier == "state"


def test_plan_routes_and_keys():
    _h, refs = synth.refs()
    cfg = json.loads(json.dumps(config.DEFAULTS))
    p = plan_mod.make(refs, cfg, web=True)
    assert p.route["state"] == "web" and p.route["slow"] == "web" and p.route["own"] == "udp"
    assert p.route["snapshot"] == "get"
    assert p.hz == {"own": 60, "ai": 20, "state": 10, "slow": 10}
    assert not p.udp_elements("state")
    p2 = plan_mod.make(refs, cfg, web=False)
    assert p2.route["state"] == "udp" and p2.route["snapshot"] == "none"
    names = [n for _k, n in p2.udp_elements("state")]
    assert "sim/cockpit2/engine/indicators/engine_speed_rpm[8]" in names
    assert "sim/cockpit2/engine/indicators/engine_speed_rpm[7]" not in names
    own = dict(p2.udp_elements("own"))
    assert p2.key_of("sim/flightmodel/position/alpha") in own
    # keys are dense and in file order; the doc round-trips
    q = plan_mod.from_doc(json.loads(json.dumps(p2.doc())))
    assert q.n_keys == p2.n_keys and q.key_of("sim/cockpit2/tcas/targets/threat", 5) == p2.key_of(
        "sim/cockpit2/tcas/targets/threat", 5)
    # a chosen rate above the Web API's 10 Hz goes over UDP
    cfg["rates"]["state"] = "20"
    assert plan_mod.make(refs, cfg, web=True).route["state"] == "udp"


def test_rates_config(tmp_path):
    f = tmp_path / "c.json"
    f.write_text(json.dumps({"rates": {"own": "30", "ai": "auto"}}), encoding="utf-8")
    cfg = config.load(f)
    assert config.rate_of(cfg, "own") == (30, False)
    assert config.rate_of(cfg, "ai") == (20, True)
    assert config.step_down(60) == 50 and config.step_down(1) == 1 and config.step_down(7) == 5
    cfg2 = config.load(tmp_path / "missing.json")
    assert (tmp_path / "missing.json").is_file() and cfg2["rates"]["own"] == "auto"


# ------------------------------------------------------------------ read-only


def test_udp_only_asks():
    protocol.check_read_only(protocol.rref_request(10, 1, "sim/time/paused"))
    protocol.check_read_only(protocol.rpos_request(30))
    for bad in (b"DREF\0" + b"\0" * 504, b"CMND\0sim/flight_controls/flaps_up", b"DATA\0" + b"\0" * 36,
                b"FAIL\x00145", b"VEHX\0", b"RESE\0"):
        with pytest.raises(protocol.WriteRefused):
            protocol.check_read_only(bad)


def test_web_only_reads():
    for ok in ("dataref_subscribe_values", "command_subscribe_is_active", "dataref_unsubscribe_values"):
        webapi.check_message({"type": ok})
    for bad in ("dataref_set_values", "command_set_is_active", None):
        with pytest.raises(webapi.WriteRefused):
            webapi.check_message({"type": bad})
    src = Path(webapi.__file__).read_text(encoding="utf-8")
    methods = set(re.findall(r'\.request\("(\w+)"', src))
    assert methods == {"GET"}


def test_websocket_frames():
    msgs = [b"x" * 10, b"y" * 300, b"z" * 70000]
    stream = b"".join(webapi.encode_frame(m) for m in msgs)
    r = webapi.FrameReader()
    got = []
    for i in range(0, len(stream), 777):  # arrives in pieces
        got += r.feed(stream[i:i + 777])
    assert [p for _op, p in got] == msgs
    # a fragmented server message (unmasked): text frame without FIN, then a continuation with FIN
    frag = bytes([0x01, 3]) + b"abc" + bytes([0x80, 2]) + b"de"
    assert webapi.FrameReader().feed(frag) == [(1, b"abcde")]


def test_rref_decode_and_rpos():
    pkts = protocol.encode_rref_answer([(i, i * 0.5) for i in range(400)])
    assert len(pkts) == 3 and all(len(p) <= 5 + 183 * 8 for p in pkts)
    pairs = protocol.decode_rref(pkts[0])
    assert int(pairs["i"][3]) == 3 and float(pairs["v"][3]) == 1.5
    r = protocol.decode_rpos(protocol.encode_rpos_answer(lat=50.123456789, lon=8.1, ele=100))
    assert r["lat"] == pytest.approx(50.123456789, abs=1e-12)


# ------------------------------------------------------------------ capture


def test_capture_survives_a_torn_tail(tmp_path):
    p = tmp_path / "a.xpcap"
    w = capture.CaptureWriter(p)
    for i in range(10):
        w.add(capture.UDP, 1000.0 + i, bytes([i]) * 50)
        w.flush()
    w.close()
    data = p.read_bytes()
    p.write_bytes(data[:-7])  # killed while writing the last chunk
    recs = list(capture.read(p))
    assert len(recs) == 9 and recs[-1][2] == bytes([8]) * 50


# ------------------------------------------------------------------ conversion


def _members(path: Path, tmp: Path) -> dict:
    out = {}
    with zipfile.ZipFile(path) as z:
        man = json.loads(z.read("manifest.json"))
        for m in man["members"]:
            f = tmp / m["name"]
            f.write_bytes(z.read(m["name"]))
            out[m["role"]] = f
    return out


def test_convert_a_flight(tmp_path):
    inst = synth.make_install(tmp_path / "xp")
    cap = synth.flight_capture(tmp_path / "f.xpcap")
    out = tmp_path / "out"
    path = convert.convert(cap, out, inst, log=lambda s: None)
    assert path is not None and path.parent == out / "xplane" / "EDDF"
    assert re.match(r"EDDF_Flight_Single-Player_\d{4}-\d\d-\d\d-\d{6}-C172\.3dheat$", path.name), path.name
    m = _members(path, tmp_path)
    assert {"table", "match", "flight", "props", "strings", "units", "events", "raw"} <= set(m)
    t = pq.read_table(m["table"])
    verdict = json.loads(t.schema.metadata[b"heat3d_check"])  # is the recording whole?
    assert verdict["game"] == "xplane" and {c["id"]: c["ok"] for c in verdict["checks"]}["people"] is True
    meta = t.schema.metadata
    hint = json.loads(meta[b"heat3d"])
    assert hint["geo"]["lat0"] == 50.0 and hint["geo"]["lon0"] == 9.0
    rows = t.to_pylist()
    own = [r for r in rows if r["Object"] == "own" and r["Event"] == ""]
    assert len(own) == 100
    assert own[0]["Name"] == "Test Plane" and own[0]["Pilot"] == "D-ETST"
    assert own[50]["IAS"] == pytest.approx((60 + 25.0) * 0.514444, rel=1e-3)
    ev = [(r["Object"], r["Event"], r["Detail"], r["Cause"]) for r in rows if r["Event"]]
    kinds = [e[1] for e in ev]
    assert ("own", "takeoff") in [(o, k) for o, k, _d, _c in ev]
    fail = [e for e in ev if e[1] == "failure"]
    assert fail and fail[0][2].startswith("Engine Failure") and "armed: at a set time" in fail[0][3]
    assert "failure_armed" in kinds and "repaired" in kinds and "crash" in kinds
    assert "fire" in kinds and "fire_out" in kinds and "launch" in kinds
    assert any(e[1] == "state" and "Master caution" in e[2] for e in ev)
    # other aircraft: spawn, takeoff, despawn of abcdef; 123456 lives to the end; names from TCAS
    ai = [e for e in ev if e[0] == "abcdef"]
    assert [e[1] for e in ai if e[1] in ("spawn", "takeoff", "despawn")] == ["spawn", "takeoff", "despawn"]
    assert any(e[1] == "state" and "LandingGear up" in e[2] for e in ai)
    assert any(e[1] == "state" and e[2].startswith("Lights") for e in ai)
    b = [r for r in rows if r["Object"] == "123456" and r["Event"] == ""]
    assert b and b[0]["Name"] == "B738" and b[0]["Coalition"] == "Allies"
    assert any(e[0] == "123456" and e[1] == "state" and "traffic advisory" in e[2] for e in ev)
    a1 = [r for r in rows if r["Object"] == "abcdef" and r["Event"] == ""]
    assert a1[0]["Pilot"] == "DLH123" and a1[0]["Name"] == "A320" and a1[0]["LightBeacon"] == 1.0
    assert any(r["Type"] == "Weapon" for r in rows)
    # every own element as a column, the rest as changes, all keys explained
    f = pq.read_table(m["flight"])
    assert "sim/flightmodel/position/alpha" in f.column_names and f.num_rows == 100
    props = pq.read_table(m["props"]).to_pylist()
    strings = pq.read_table(m["strings"]).to_pylist()
    qnh = next(s["Key"] for s in strings if s["Dataref"] == "sim/weather/aircraft/qnh_pas")
    assert [p["Value"] for p in props if p["Key"] == qnh] == [101325.0, 101300.0]
    assert any(p["Text"] == "Test Plane" for p in props)
    units = {u["Object"]: u for u in pq.read_table(m["units"]).to_pylist()}
    assert units["abcdef"]["Takeoffs"] == 1 and "own" in units
    doc = json.loads(m["match"].read_text(encoding="utf-8"))
    assert doc["format"] == "heat3d-sim-recording" and doc["airport"]["icao"] == "EDDF"
    assert doc["rates"]["requested"]["own"] == 60 and doc["recorder_cost"]["samples"] == 1
    assert doc["aircraft"]["icao"] == "C172" and doc["other_aircraft"] == 2
    raw = pq.read_table(m["raw"])
    assert raw.num_rows == sum(1 for _ in capture.read(cap))
    footer = json.loads(meta[b"acmi"])
    assert footer["rates"]["requested"]["ai"] == 20 and footer["geo"]["lat0"] == 50.0


def test_convert_web_values_plugins_and_commands(tmp_path):
    inst = synth.make_install(tmp_path / "xp")
    cap = synth.flight_capture(tmp_path / "f.xpcap", web=True)
    path = convert.convert(cap, tmp_path / "out", inst, log=lambda s: None)
    m = _members(path, tmp_path)
    strings = pq.read_table(m["strings"]).to_pylist()
    plug = [s for s in strings if s["Dataref"] == "laminar/c172/fuel/selector"]
    assert plug and plug[0]["Source"].startswith("Web API") and plug[0]["Length"] == 3
    props = pq.read_table(m["props"]).to_pylist()
    k = plug[0]["Key"]
    assert [p["Value"] for p in props if p["Key"] == k + 1] == [2.0, 5.0]
    assert any(p["Text"] == "Web Plane" for p in props)
    afl = next(s["Key"] for s in strings if s["Dataref"] == "sim/airfoils/afl_cl")
    assert [p["Value"] for p in props if afl <= p["Key"] < afl + 6] == [0.1, 0.2, 0.3, 0.4, 0.5, 0.6]
    rows = pq.read_table(m["table"]).to_pylist()
    cmds = [(r["Detail"], r["To"]) for r in rows if r["Event"] == "command"]
    assert cmds == [("sim/flight_controls/flaps_down", "1"), ("sim/flight_controls/flaps_down", "0")]


def test_no_position_no_file(tmp_path):
    p = tmp_path / "e.xpcap"
    _h, refs = synth.refs()
    w = capture.CaptureWriter(p)
    w.add_json(capture.PLAN, 1.0, plan_mod.make(refs, dict(config.DEFAULTS), False).doc())
    w.close()
    assert convert.convert(p, tmp_path / "out", None, log=lambda s: None) is None


# ------------------------------------------------------------------ the live recorder against a fake X-Plane


@pytest.fixture
def fast(monkeypatch):
    monkeypatch.setattr(recorder, "BASELINE_S", 0.15)
    monkeypatch.setattr(recorder, "SETTLE_S", 0.02)
    monkeypatch.setattr(recorder, "MEASURE_S", 0.15)
    monkeypatch.setattr(protocol, "BATCH_GAP_S", 0.005)


def _recorder(tmp_path, fake, rates=None):
    _h, refs = synth.refs()
    cfg = json.loads(json.dumps(config.DEFAULTS))
    cfg.update(port=fake.port, listen_port=0, route="udp")
    if rates:
        cfg["rates"].update(rates)
    rec = recorder.Recorder(cfg, refs, tmp_path / "caps", web=False, log=lambda s: None)
    fake.plan = rec.plan
    return rec


def _drive(rec, fake, seconds):
    import time

    end = time.monotonic() + seconds
    while time.monotonic() < end:
        rec.step(0.001)
        fake.frame()
        time.sleep(0.004)


def test_live_recording_subscribes_everything_read_only(tmp_path, fast):
    fake = synth.FakeXPlane(None)
    rec = _recorder(tmp_path, fake)
    _drive(rec, fake, 1.6)
    assert rec.governor.done, rec.governor.phase
    files = list(rec.files)
    rec.finish()
    fake.pump()
    assert fake.received and all(d[:5] in (b"RREF\0", b"RPOS\0") for d in fake.received)
    asked = {struct.unpack_from("<i", d, 9)[0] for d in fake.received if d[:5] == b"RREF\0"}
    for tier in ("own", "ai", "state", "slow"):
        assert {k for k, _n in rec.plan.udp_elements(tier)} <= asked
    assert not fake.subs  # everything stopped again at the end
    assert len(files) == 1 and files[0].is_file() and not files[0].with_name(files[0].name + ".open").exists()
    kinds = [k for k, _t, _p in capture.read(files[0])]
    assert kinds[0] == capture.PLAN and capture.UDP in kinds and capture.COST in kinds
    notes = [json.loads(p) for k, _t, p in capture.read(files[0]) if k == capture.NOTE]
    assert [n["action"] for n in notes if n["what"] == "rate"] == ["kept"] * 4
    fake.close()


def test_governor_steps_an_auto_tier_down(tmp_path, fast):
    # X-Plane gets slower once more than 600 subscriptions run (the state tier): auto steps it down, the fixed
    # own rate stays
    fake = synth.FakeXPlane(None, frame_period=lambda subs: 0.0166 if subs < 600 else 0.025)
    rec = _recorder(tmp_path, fake, rates={"own": "30"})
    notes = rec.governor.decisions
    for _ in range(40):  # the decision, not a stretch of wall clock: a busy PC gets fewer steps done in it
        _drive(rec, fake, 0.5)
        if any(d["tier"] == "state" and d["action"].startswith("rate down") for d in notes):
            break
    assert any(d["tier"] == "state" and d["action"].startswith("rate down") for d in notes), notes
    assert rec.plan.hz["state"] < 10 and rec.plan.hz["own"] == 30
    rec.finish()
    fake.close()


def test_new_flight_starts_a_new_file(tmp_path, fast):
    fake = synth.FakeXPlane(None)
    rec = _recorder(tmp_path, fake)
    _drive(rec, fake, 0.5)
    fake.flight_time = 0.0  # a new flight: the flight time went back
    _drive(rec, fake, 0.3)
    rec.finish()
    assert len(rec.files) == 2
    fake.close()


# ------------------------------------------------------------------ inventory, watch, app


def test_inventory_tables(tmp_path):
    from heat3d_ext_xplane import inventory

    inst = synth.make_install(tmp_path / "xp")
    doc = inventory.build(inst, web=False)
    assert doc["datarefs"] == len(synth.refs()[1]) and doc["udp_elements"]["ai"] > 0
    md = inventory.markdown(doc)
    assert "Coverage: exposed vs recorded" in md and "Tacview vs ours" in md


def test_watch_finished_and_once(tmp_path):
    from heat3d_ext_xplane import watch

    inst = synth.make_install(tmp_path / "xp")
    folder = config.captures_dir()
    folder.mkdir(parents=True)
    cap = synth.flight_capture(folder / "x.xpcap")
    marker = cap.with_name(cap.name + ".open")
    marker.write_text("999999", encoding="utf-8")  # a recorder that is gone
    import os
    import time

    os.utime(cap, (time.time() - 60, time.time() - 60))
    assert watch.finished(cap)
    n = watch.run(folder, tmp_path / "out", inst, config.load(), once=True, log=lambda s: None)
    assert n == 1 and not cap.exists()  # converted, capture removed (its bytes are in the raw member)
    assert list((tmp_path / "out" / "xplane").rglob("*.3dheat"))


def test_standalone_spec_tasks(tmp_path):
    from heat3d_ext_xplane.standalone_spec import SPEC

    assert SPEC.tray and SPEC.games[0].key == "xplane"
    rec = next(t for t in SPEC.tasks if t.kind == "live")
    argv = rec.argv({"out": "O", "own": "60", "ai": "auto", "state": "10", "slow": "1"}, tmp_path)
    assert argv == ["heat3d-xplane", "record", "--watch", "-o", "O", "--own-hz", "60", "--ai-hz", "auto",
                    "--state-hz", "10", "--slow-hz", "1"]
    assert all(i.kind == "choice" for i in rec.inputs[1:])
    inst = synth.make_install(tmp_path / "xp")
    assert SPEC.games[0].find(str(inst)) == inst
    assert SPEC.games[0].build(inst).startswith("12.4.3")


def test_live_web_api_subscribes_and_only_reads(tmp_path, fast):
    listed = [{"id": 11, "name": "sim/weather/aircraft/qnh_pas", "value_type": "float"},
              {"id": 12, "name": "laminar/c172/fuel/selector", "value_type": "float_array"},
              {"id": 13, "name": "sim/aircraft/view/acf_ui_name", "value_type": "data"},
              {"id": 14, "name": "sim/airfoils/afl_cl", "value_type": "float_array"},
              {"id": 15, "name": "sim/flightmodel/position/alpha", "value_type": "float"},
              {"id": 16, "name": "sim/aircraft/view/acf_livery_path", "value_type": "data"}]
    web = synth.FakeWebAPI(listed, [{"id": 900, "name": "sim/flight_controls/flaps_down"}],
                           {"11": 99000.0, "12": [1, 2, 3]})
    fake = synth.FakeXPlane(None)
    _h, refs = synth.refs()
    cfg = json.loads(json.dumps(config.DEFAULTS))
    cfg.update(port=fake.port, listen_port=0, web_port=web.port, route="auto")
    rec = recorder.Recorder(cfg, refs, tmp_path / "caps", log=lambda s: None)
    fake.plan = rec.plan
    assert rec.websd is not None and rec.plan.route["state"] == "web"
    _drive(rec, fake, 2.0)
    files = list(rec.files)
    rec.finish()
    web.close()
    fake.close()
    assert all(r.startswith("GET ") for r in web.requests), web.requests
    assert {m["type"] for m in web.ws_messages} == {"dataref_subscribe_values", "command_subscribe_is_active"}
    sub = [d["id"] for m in web.ws_messages if m["type"] == "dataref_subscribe_values" for d in m["params"]["datarefs"]]
    assert 11 in sub and 12 in sub and 13 in sub and 15 not in sub  # own tier stays on UDP
    assert any("/datarefs/14/value" in r for r in web.requests)  # airfoil table read whole once
    assert any("/datarefs/16/value" in r for r in web.requests)  # the slow livery path by GET
    # state-tier datarefs never over UDP when the Web API carries them
    state_keys = {rec.plan.key_of("sim/weather/aircraft/qnh_pas")}
    asked = {struct.unpack_from("<i", d, 9)[0] for d in fake.received if d[:5] == b"RREF\0"}
    assert not (state_keys & asked)
    kinds = [k for f in files for k, _t, _p in capture.read(f)]
    assert capture.WEB in kinds and capture.HTTP in kinds
    out = convert.convert(files[0], tmp_path / "out", synth.make_install(tmp_path / "xp"), log=lambda s: None)
    m = _members(out, tmp_path)
    strings = pq.read_table(m["strings"]).to_pylist()
    assert any(s["Dataref"] == "laminar/c172/fuel/selector" for s in strings)


# ------------------------------------------------------------------ other users of X-Plane's data keep working


NEVER = (b"DATA", b"DSEL", b"USEL", b"DCOC", b"UCOC", b"DREF", b"CMND", b"ISE4", b"ISE6", b"VEHX", b"VEHS", b"FAIL",
         b"RECO", b"RESE", b"ACFN", b"PREL", b"ACPR", b"SIMO", b"OBJN", b"OBJL", b"ALRT", b"SOUN", b"QUIT", b"SHUT")


def test_static_only_rref_rpos_and_web_get_subscribe():
    """(a) Only RREF/RPOS datagrams and Web API GET/subscribe are ever sent - checked on the code and the guards."""
    for label in NEVER:
        with pytest.raises(protocol.WriteRefused):
            protocol.check_read_only(label + b"\0" + b"\0" * 40)
    pkg = Path(protocol.__file__).parent
    for f in pkg.rglob("*.py"):
        if f.parent.name == "app":
            continue
        src = f.read_text(encoding="utf-8")
        for label in NEVER:
            assert f'b"{label.decode()}' not in src, (f.name, label)  # no such datagram is ever built
        assert "sendto(" not in src or f.name == "protocol.py", f.name  # every datagram goes through the guard
    web = (pkg / "webapi.py").read_text(encoding="utf-8")
    assert set(re.findall(r'\.request\("(\w+)"', web)) == {"GET"}
    assert webapi.ALLOWED_WS == {"dataref_subscribe_values", "dataref_unsubscribe_values",
                                 "command_subscribe_is_active", "command_unsubscribe_is_active"}


def test_bound_port_is_ephemeral_and_never_an_xplane_port(tmp_path):
    """(b) The recorder's own socket: an ephemeral port, never 49000-49010, 49707, 8086 - even when asked for one."""
    _h, refs = synth.refs()
    for asked in (0, 49000, 49001, 49002, 49003, 8086, 49707, 1234):
        cfg = json.loads(json.dumps(config.DEFAULTS))
        cfg.update(route="udp", listen_port=asked)
        rec = recorder.Recorder(cfg, refs, tmp_path / "caps", web=False, log=lambda s: None)
        port = rec.sock.sock.getsockname()[1]
        assert port not in protocol.FORBIDDEN_PORTS
        assert asked == 0 or port != asked  # a fixed or X-Plane port asked for is replaced by an ephemeral one
        assert rec.sock.port == port
        rec.sock.close()
    assert {49000, 49001, 49002, 49003} <= protocol.FORBIDDEN_PORTS
    assert config.DEFAULTS["listen_port"] == 0


def test_stop_sends_freq0_only_for_our_own_indices(tmp_path, fast):
    """(c) On stop: freq 0 for exactly the indices this socket subscribed, nothing for anyone else's."""
    fake = synth.FakeXPlane(None)
    rec = _recorder(tmp_path, fake)
    _drive(rec, fake, 1.0)
    fake.pump()
    ours = {struct.unpack_from("<i", d, 9)[0] for d in fake.received
            if d[:5] == b"RREF\0" and struct.unpack_from("<i", d, 5)[0] > 0}
    before = len(fake.received)
    rec.finish()
    fake.pump()
    stops = [d for d in fake.received[before:] if d[:5] == b"RREF\0"]
    assert stops and all(struct.unpack_from("<i", d, 5)[0] == 0 for d in stops)
    assert {struct.unpack_from("<i", d, 9)[0] for d in stops} == ours
    assert not fake.subs
    # a stop for an index this socket never asked for is not sent at all
    s = protocol.ReadOnlySocket("127.0.0.1", fake.port)
    s.send(protocol.rref_request(0, 4242, "sim/time/paused"))
    s.send(protocol.rpos_request(0))
    assert s.sent == 0
    s.close()
    fake.close()
