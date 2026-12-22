"""Synthetic X-Plane: a small DataRefs.txt written by the tests, captures and UDP answers made up here."""

from __future__ import annotations

import base64
import json
import math
import socket
from pathlib import Path

from heat3d_ext_xplane import capture, config, datarefs as dr, plan as plan_mod, protocol

T = "\t"


def line(name, typ, w, units, desc):
    return T.join([name, typ, w, units, desc])


DATAREFS_TXT = "\n".join([
    "2 1210 Mon Nov  9 16:33:29 2026",
    "",
    line("sim/flightmodel/position/indicated_airspeed", "float", "y", "kias", "Air speed indicated"),
    line("sim/flightmodel/position/true_airspeed", "float", "n", "m/s", "TAS"),
    line("sim/flightmodel/position/alpha", "float", "n", "degrees", "AoA"),
    line("sim/flightmodel/position/vh_ind", "float", "n", "meters/second", "VVI"),
    line("sim/flightmodel/position/local_x", "double", "y", "meters", "local x"),
    line("sim/flightmodel/position/local_y", "double", "y", "meters", "local y"),
    line("sim/flightmodel/position/local_z", "double", "y", "meters", "local z"),
    line("sim/flightmodel/forces/g_nrml", "float", "n", "Gs", "normal g"),
    line("sim/flightmodel/failures/onground_any", "int", "y", "???", "on ground"),
    line("sim/flightmodel/failures/over_g", "int", "y", "boolean", "Aircraft is over its G-load limit."),
    line("sim/flightmodel2/misc/has_crashed", "int", "n", "boolean", "True if the aircraft is in a crashed state"),
    line("sim/flightmodel2/engines/is_on_fire", "float[16]", "n", "0..1", "Engine fire"),
    line("sim/cockpit2/engine/indicators/engine_speed_rpm", "float[16]", "n", "rpm", "Engine speed"),
    line("sim/flightmodel2/wing/elements/element_AOA_deg", "float[32][10]", "n", "deg", "wing elements"),
    line("sim/time/total_flight_time_sec", "float", "y", "seconds", "flight time"),
    line("sim/time/framerate_period", "float", "n", "secs", "frame period"),
    line("sim/time/paused", "int", "n", "boolean", "paused"),
    line("sim/weapons/action_mode", "int[25]", "n", "enum", "0 = carriage, 1 = firing, 2 = destroyed"),
    line("sim/weapons/mis_drag_co", "float[25]", "y", "???", "missile drag"),
    line("sim/weapons/x", "float[25]", "y", "meters", "weapon x"),
    line("sim/weapons/y", "float[25]", "y", "meters", "weapon y"),
    line("sim/weapons/z", "float[25]", "y", "meters", "weapon z"),
    line("sim/cockpit2/tcas/targets/modeS_id", "int[64]", "y", "integer", "mode S id"),
    line("sim/cockpit2/tcas/targets/modeC_code", "int[64]", "y", "integer", "squawk"),
    line("sim/cockpit2/tcas/targets/flight_id", "byte[512]", "y", "string", "7 character Flight ID"),
    line("sim/cockpit2/tcas/targets/icao_type", "byte[512]", "y", "string", "7 character ICAO code"),
    line("sim/cockpit2/tcas/targets/position/lat", "float[64]", "n", "degrees", "lat"),
    line("sim/cockpit2/tcas/targets/position/lon", "float[64]", "n", "degrees", "lon"),
    line("sim/cockpit2/tcas/targets/position/ele", "float[64]", "n", "meter", "ele"),
    line("sim/cockpit2/tcas/targets/position/psi", "float[64]", "y", "degrees", "heading"),
    line("sim/cockpit2/tcas/targets/position/weight_on_wheels", "int[64]", "y", "boolean", "wow"),
    line("sim/cockpit2/tcas/targets/position/gear_deploy", "float[64]", "y", "ratio", "gear"),
    line("sim/cockpit2/tcas/targets/position/lights", "int[64]", "y", "bitfield", "lights"),
    line("sim/cockpit2/tcas/targets/threat", "int[64]", "y", "enum", "threat"),
    line("sim/multiplayer/position/plane1_lat", "double", "y", "degrees", "Plane 1 lat"),
    line("sim/multiplayer/position/plane1_gear_deploy", "float[10]", "y", "ratio", "gear"),
    line("sim/multiplayer/combat/team_status", "int[20]", "n", "enum", "team"),
    line("sim/operation/failures/rel_engfai0", "int", "y", "failure_enum", "Engine Failure - engine 1 loss of power"),
    line("sim/operation/failures/rel_vacuum", "int", "y", "failure_enum", "Vacuum system 1 - Pump Failure"),
    line("sim/cockpit2/annunciators/master_caution", "int", "n", "boolean", "Master caution"),
    line("sim/weather/aircraft/qnh_pas", "float", "n", "pascal", "QNH"),
    line("sim/weather/cloud_type[0]", "int", "y", "enum", "cloud layer 0"),
    line("sim/aircraft/view/acf_ui_name", "byte[250]", "n", "string", "ACF name as seen in the UI"),
    line("sim/aircraft/view/acf_ICAO", "byte[40]", "y", "string", "ICAO code for aircraft"),
    line("sim/aircraft/view/acf_tailnum", "byte[40]", "y", "string", "Tail number"),
    line("sim/aircraft/view/acf_livery_path", "byte[]", "n", "string",
         "Path of current livery. WARNING: slow dataref, don't read a lot!"),
    line("sim/airfoils/afl_cl", "float[2][3]", "y", "???", "airfoil table"),
    line("sim/version/xplane_internal_version", "int", "n", "integer", "version"),
    "",
])


def make_install(root: Path) -> Path:
    plug = root / "Resources" / "plugins"
    plug.mkdir(parents=True, exist_ok=True)
    (plug / "DataRefs.txt").write_text(DATAREFS_TXT, encoding="utf-8")
    meta = root / "Resources" / "default data"
    meta.mkdir(parents=True, exist_ok=True)
    (meta / "earth_aptmeta.dat").write_text(
        "I\n1210 Version - synthetic\n\nEDDF ED  50.033333333    8.570555556   364 P  5000 0  5000 FL070\n"
        "KSEA K1  47.449888889 -122.311777778   433 P 18000 0 18000 FL180\n", encoding="utf-8")
    (root / "Log.txt").write_text("Log.txt for X-Plane 12.4.3-r2-synthetic (build 1)\n", encoding="utf-8")
    return root


def refs():
    return dr.parse(DATAREFS_TXT)


def byte_values(text: str, length: int) -> list[float]:
    b = text.encode()[:length]
    return [float(x) for x in b] + [0.0] * (length - len(b))


class Sim:
    """A flight's values by dataref name; answers as X-Plane would (RREF pairs by key, RPOS)."""

    def __init__(self, plan: plan_mod.Plan):
        self.plan = plan
        self.values: dict[int, float] = {}

    def set(self, name: str, value, index: int = 0) -> None:
        k = self.plan.key_of(name, index)
        assert k is not None, name
        if isinstance(value, str):
            d = self.plan.refs[self.plan.by_name[name]]
            for i, v in enumerate(byte_values(value, d.length)):
                self.values[k + i] = v
        else:
            self.values[k] = float(value)

    def set_slot_text(self, name: str, slot: int, text: str, per: int = 8) -> None:
        k = self.plan.key_of(name)
        for i, v in enumerate(byte_values(text, per)):
            self.values[k + slot * per + i] = v

    def rref(self, keys=None) -> list[bytes]:
        keys = sorted(self.values) if keys is None else keys
        return protocol.encode_rref_answer([(k, self.values.get(k, 0.0)) for k in keys])


def flight_capture(path: Path, web: bool = False) -> Path:
    """Ten seconds at 10 Hz near EDDF: takeoff, an armed then failed engine, a repair, a crash; two AI aircraft."""
    header, rs = refs()
    cfg = json.loads(json.dumps(config.DEFAULTS))
    cfg["route"] = "udp"
    plan = plan_mod.make(rs, cfg, web=False)
    sim = Sim(plan)
    w = capture.CaptureWriter(path)
    t0 = 1_766_400_000.0
    w.add_json(capture.PLAN, t0, {**plan.doc(), "recorder": {"name": "heat3d-xplane", "version": "test",
                                                              "datarefs_txt": header}})
    w.add_json(capture.NOTE, t0, {"what": "baseline", "frame_period_s": 0.0166})
    sim.set("sim/aircraft/view/acf_ui_name", "Test Plane")
    sim.set("sim/aircraft/view/acf_ICAO", "C172")
    sim.set("sim/aircraft/view/acf_tailnum", "D-ETST")
    sim.set_slot_text("sim/cockpit2/tcas/targets/flight_id", 1, "DLH123")
    sim.set_slot_text("sim/cockpit2/tcas/targets/icao_type", 1, "A320")
    sim.set_slot_text("sim/cockpit2/tcas/targets/icao_type", 2, "B738")
    sim.set("sim/multiplayer/combat/team_status", 1, 2)
    lat, lon = 50.0333, 8.5706
    for n in range(100):
        t = t0 + 0.5 + n * 0.1
        s = n * 0.1
        on_ground = 1 if s < 3 else 0
        sim.set("sim/flightmodel/failures/onground_any", on_ground)
        sim.set("sim/flightmodel/position/indicated_airspeed", 60 + s * 5)
        sim.set("sim/flightmodel/position/vh_ind", -1.5 if on_ground else 3.0)
        sim.set("sim/flightmodel/forces/g_nrml", 1.0)
        sim.set("sim/time/total_flight_time_sec", 100 + s)
        sim.set("sim/time/framerate_period", 0.0166)
        sim.set("sim/flightmodel/position/local_x", 0.0)
        sim.set("sim/flightmodel/position/local_y", 100.0 + s)
        sim.set("sim/flightmodel/position/local_z", 0.0)
        sim.set("sim/operation/failures/rel_engfai0", 0 if s < 4 else 2 if s < 5 else 6 if s < 8 else 0)
        sim.set("sim/flightmodel2/misc/has_crashed", 1 if s >= 9 else 0)
        sim.set("sim/flightmodel2/engines/is_on_fire", 0.5 if 6 <= s < 7 else 0.0, 0)
        sim.set("sim/weather/aircraft/qnh_pas", 101325 if s < 5 else 101300)
        sim.set("sim/cockpit2/annunciators/master_caution", 1 if 5 <= s < 8 else 0)
        sim.set("sim/weapons/action_mode", 1 if 2 <= s < 3 else 0, 0)
        sim.set("sim/weapons/mis_drag_co", 0.3, 0)
        sim.set("sim/weapons/x", 50.0 * (s - 2), 0)
        sim.set("sim/weapons/y", 100.0 + s, 0)
        sim.set("sim/weapons/z", -100.0 * (s - 2), 0)
        # AI slot 1 from 1 s to 6 s, slot 2 all along
        alive1 = 1 <= s < 6
        sim.set("sim/cockpit2/tcas/targets/modeS_id", 0xABCDEF if alive1 else 0, 1)
        sim.set("sim/cockpit2/tcas/targets/position/lat", lat + 0.01 if alive1 else 0, 1)
        sim.set("sim/cockpit2/tcas/targets/position/lon", lon + 0.01 * s if alive1 else 0, 1)
        sim.set("sim/cockpit2/tcas/targets/position/ele", 300 + 10 * s, 1)
        sim.set("sim/cockpit2/tcas/targets/position/weight_on_wheels", 1 if s < 2 else 0, 1)
        sim.set("sim/cockpit2/tcas/targets/position/gear_deploy", 1.0 if s < 3 else 0.0, 1)
        sim.set("sim/cockpit2/tcas/targets/position/lights", 1 | 4 if s < 4 else 1 | 4 | 8, 1)
        sim.set("sim/cockpit2/tcas/targets/modeS_id", 0x123456, 2)
        sim.set("sim/cockpit2/tcas/targets/position/lat", lat - 0.02, 2)
        sim.set("sim/cockpit2/tcas/targets/position/lon", lon, 2)
        sim.set("sim/cockpit2/tcas/targets/position/ele", 1000, 2)
        sim.set("sim/cockpit2/tcas/targets/threat", 0 if s < 5 else 2, 2)
        for p in sim.rref():
            w.add(capture.UDP, t, p)
        w.add(capture.UDP, t, protocol.encode_rpos_answer(lat=lat + 0.0005 * s, lon=lon, ele=110 + (0 if s < 3 else
                                                           20 * (s - 3)), agl=0 if s < 3 else 20 * (s - 3),
                                                           pitch=2, heading=0, roll=0, vy=3.0))
    if web:
        web_records(w, t0 + 10.6, plan)
    w.add_json(capture.COST, t0 + 10.5, {"cpu_share": 0.01, "udp_packets_per_s": 20, "udp_values_per_s": 2000,
                                         "udp_bytes_per_s": 16000, "handle_us_p99": 40,
                                         "sim_frame_period_s_median": 0.0167})
    w.add_json(capture.NOTE, t0 + 10.6, {"what": "file_end", "why": "test"})
    w.close()
    return path


def web_records(w: capture.CaptureWriter, t: float, plan) -> None:
    listed = [{"id": 11, "name": "sim/weather/aircraft/qnh_pas", "value_type": "float"},
              {"id": 12, "name": "laminar/c172/fuel/selector", "value_type": "float_array"},
              {"id": 13, "name": "sim/aircraft/view/acf_ui_name", "value_type": "data"},
              {"id": 14, "name": "sim/airfoils/afl_cl", "value_type": "float_array"}]
    w.add_json(capture.HTTP, t, {"what": "datarefs", "version": "v3",
                                 "capabilities": {"api": {"versions": ["v1", "v2", "v3"]}}, "data": listed})
    w.add_json(capture.HTTP, t, {"what": "commands", "data": [{"id": 900, "name": "sim/flight_controls/flaps_down"}]})
    w.add_json(capture.HTTP, t, {"what": "value", "id": 14, "name": "sim/airfoils/afl_cl",
                                 "data": [0.1, 0.2, 0.3, 0.4, 0.5, 0.6]})
    msg = {"type": "dataref_update_values", "data": {
        "11": 99000.5, "12": [1, 2, 3], "13": base64.b64encode(b"Web Plane\0\0").decode()}}
    w.add(capture.WEB, t + 0.1, json.dumps(msg).encode())
    w.add(capture.WEB, t + 0.2, json.dumps({"type": "dataref_update_values", "data": {"12": [1, 5, 3]}}).encode())
    w.add(capture.WEB, t + 0.3, json.dumps({"type": "command_update_is_active", "data": {"900": True}}).encode())
    w.add(capture.WEB, t + 0.4, json.dumps({"type": "command_update_is_active", "data": {"900": False}}).encode())


class FakeXPlane:
    """A UDP peer on localhost answering RREF/RPOS subscriptions like X-Plane does (every `frame()` call)."""

    def __init__(self, plan, frame_period=lambda subs: 0.0166):
        self.sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        self.sock.setsockopt(socket.SOL_SOCKET, socket.SO_RCVBUF, 8 << 20)  # X-Plane reads every frame
        self.sock.bind(("127.0.0.1", 0))
        self.sock.setblocking(False)
        self.port = self.sock.getsockname()[1]
        self.plan = plan
        self.subs: dict[int, tuple[int, str]] = {}  # index -> (freq, name)
        self.rpos_hz = 0
        self.peer = None
        self.received: list[bytes] = []
        self.flight_time = 10.0
        self.frame_period = frame_period
        self.n = 0

    def pump(self) -> None:
        while True:
            try:
                data, addr = self.sock.recvfrom(65535)
            except (BlockingIOError, OSError):
                break
            self.received.append(data)
            self.peer = addr
            if data[:5] == b"RREF\0":
                import struct

                freq, idx = struct.unpack_from("<ii", data, 5)
                name = data[13:413].split(b"\0", 1)[0].decode()
                if freq == 0:
                    self.subs.pop(idx, None)
                else:
                    self.subs[idx] = (freq, name)
            elif data[:5] == b"RPOS\0":
                self.rpos_hz = int(data[5:].split(b"\0", 1)[0] or b"0")

    def value(self, name: str) -> float:
        base = name.split("[", 1)[0]
        if base == "sim/time/total_flight_time_sec":
            return self.flight_time
        if base == "sim/time/framerate_period":
            return self.frame_period(len(self.subs))
        return 1.0

    def frame(self) -> None:
        self.pump()
        if self.peer is None:
            return
        self.n += 1
        self.flight_time += 0.0166
        pairs = [(i, self.value(n)) for i, (f, n) in self.subs.items()]
        for p in protocol.encode_rref_answer(pairs):
            self.sock.sendto(p, self.peer)
        if self.rpos_hz:
            self.sock.sendto(protocol.encode_rpos_answer(lat=47.45, lon=-122.31, ele=200), self.peer)

    def close(self) -> None:
        self.sock.close()


def finite(x) -> bool:
    return isinstance(x, float) and math.isfinite(x)


class FakeWebAPI:
    """X-Plane's Web API on localhost (a thread): REST GETs and one WebSocket, recording every request."""

    def __init__(self, listed, commands, values):
        import threading

        self.listed, self.commands, self.values = listed, commands, values
        self.requests: list[str] = []  # "GET /path" lines
        self.ws_messages: list[dict] = []
        self.srv = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        self.srv.bind(("127.0.0.1", 0))
        self.srv.listen(8)
        self.srv.settimeout(0.2)
        self.port = self.srv.getsockname()[1]
        self.stop = False
        self.thread = threading.Thread(target=self.serve, daemon=True)
        self.thread.start()

    def serve(self):
        import threading

        while not self.stop:
            try:
                c, _ = self.srv.accept()
            except OSError:
                continue
            threading.Thread(target=self.handle, args=(c,), daemon=True).start()

    def handle(self, c):
        import base64 as b64
        import hashlib

        from heat3d_ext_xplane import webapi

        c.settimeout(2.0)
        head = b""
        while b"\r\n\r\n" not in head:
            chunk = c.recv(4096)
            if not chunk:
                return
            head += chunk
        first = head.split(b"\r\n", 1)[0].decode()
        self.requests.append(first)
        method, path = first.split(" ")[:2]
        if b"Upgrade: websocket" in head:
            key = [ln.split(b": ", 1)[1] for ln in head.split(b"\r\n") if ln.lower().startswith(b"sec-websocket-key")][0]
            acc = b64.b64encode(hashlib.sha1(key + b"258EAFA5-E914-47DA-95CA-C5AB0DC11B85").digest())
            c.sendall(b"HTTP/1.1 101 Switching Protocols\r\nUpgrade: websocket\r\nConnection: Upgrade\r\n"
                      b"Sec-WebSocket-Accept: " + acc + b"\r\n\r\n")
            reader = webapi.FrameReader()
            c.settimeout(0.1)
            sent = False
            while not self.stop:
                try:
                    data = c.recv(65536)
                    if not data:
                        break
                except socket.timeout:
                    data = b""
                except OSError:
                    break
                for op, payload in reader.feed(data):
                    if op == 1:
                        self.ws_messages.append(json.loads(payload))
                    elif op == 8:
                        c.close()
                        return
                if self.ws_messages and not sent:
                    sent = True
                    msg = json.dumps({"type": "dataref_update_values", "data": self.values}).encode()
                    c.sendall(bytes([0x81, 126]) + len(msg).to_bytes(2, "big") + msg)
            c.close()
            return
        body = None
        if path == "/api/capabilities":
            body = {"api": {"versions": ["v1", "v2", "v3"]}, "x-plane": {"version": "12.4.3"}}
        elif path == "/api/v3/datarefs":
            body = {"data": self.listed}
        elif path == "/api/v3/commands":
            body = {"data": self.commands}
        elif path.startswith("/api/v3/datarefs/") and path.endswith("/value"):
            ident = path.split("/")[4]
            body = {"data": [0.1, 0.2, 0.3, 0.4, 0.5, 0.6] if ident == "14" else "AA=="}
        data = json.dumps(body).encode() if body is not None else b"{}"
        status = b"200 OK" if body is not None else b"404 Not Found"
        c.sendall(b"HTTP/1.1 " + status + b"\r\nContent-Type: application/json\r\nContent-Length: "
                  + str(len(data)).encode() + b"\r\nConnection: close\r\n\r\n" + data)
        c.close()

    def close(self):
        self.stop = True
        self.thread.join(2.0)
        self.srv.close()
