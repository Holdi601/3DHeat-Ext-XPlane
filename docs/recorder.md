# X-Plane 12 flight recorder

`heat3d-xplane` records X-Plane 12 flights for the 3DHeat viewer. It only reads: it asks X-Plane for values and never
sets a value, runs a command or changes a setting. Each flight becomes one `.3dheat` match file.

## Before the first flight

In X-Plane: **Settings > Network > turn on "Accept incoming connections"**. Without it X-Plane 12 does not answer
the recorder (and its Web API answers "forbidden"). Nothing else needs to be installed or changed.

## Use

App: start **3DHeat X-Plane**, choose **Record X-Plane flights**, press **Start recording**, fly. The recorder sits
in the tray. When a flight ends (a new flight, another aircraft, a crash reset, or X-Plane closed) the file is
written to `%LOCALAPPDATA%\3DHeat\recordings\xplane\<Airport>\`.

Command line:

    heat3d-xplane record --watch            record, convert each flight when it ends
    heat3d-xplane convert [--all]           convert the last (or every) recorded flight
    heat3d-xplane watch [--once]            convert finished flights as they appear
    heat3d-xplane inventory [--json]        what X-Plane exposes and how it is recorded
    heat3d-xplane status                    is X-Plane ready (UDP and Web API answer)?

## Routes

1. **UDP** (port 49000, X-Plane's "Exchanging Data with X-Plane" in `<X-Plane>\Instructions\`): `RREF` asks for one
   dataref element at a rate, `RPOS` for the own position as doubles. These two are the only datagrams the recorder
   can send (`protocol.ReadOnlySocket` refuses every other kind). Requests go 100 at a time, 100 ms apart, as the
   document asks (X-Plane takes about 148 a frame). Answers carry up to 183 values a datagram. The recorder listens
   on its own ephemeral port on localhost (the last run's port when it is free, so a recorder that was stopped hard
   and started again receives the same stream), never 49000-49010, 49707 or 8086. On exit it stops (freq 0) exactly
   the subscriptions its socket made.

Other users of X-Plane's data keep working: the recorder never sends DATA/DSEL/USEL, never changes the Data Output
screen or the addresses X-Plane sends data to (ISE4/ISE6), writes nothing into the X-Plane folder or its
preferences, and leaves port 49000-49003 to X-Plane and its listeners. Tacview's X-Plane plugin runs inside X-Plane
and is not affected; RREF answers go only to the socket that asked.
2. **Web API** (X-Plane 12.1.1 and up, port 8086): lists every dataref X-Plane has at that moment, including those
   of plugins and third-party aircraft that are not in DataRefs.txt; sends whole arrays, strings and doubles; pushes
   changes 10 times a second; reports which commands are active (pilot inputs). Only GET requests and
   subscribe/unsubscribe messages are ever sent (`webapi.ReadOnlyWeb`).

## What is recorded

The list comes from X-Plane's own `Resources\plugins\DataRefs.txt`, read on your machine at every start, so a new
X-Plane version adds its new datarefs with no change to the recorder. X-Plane 12.4.3: 5,688 datarefs, 571,202
elements (arrays counted per element). Every element gets a key (= the RREF index) and a tier:

| tier | what | elements (12.4.3) | default rate | route |
|---|---|---|---|---|
| own | your aircraft in motion: position, forces, controls, gear, engines 1-8, weapons in flight, time | 3,838 | auto from 60 Hz, + RPOS | UDP |
| ai | every other aircraft: TCAS targets 0-63, multiplayer planes 1-19 | 5,457 | auto from 20 Hz | UDP |
| state | everything else that changes: cockpit, systems, failures, weather, ATC, engines 9-16, wing elements | 32,322 | 10 Hz | Web API (on change), else UDP |
| slow | configuration: aircraft file values, graphics, prefs, joystick, network, version, strings | 43,473 | Web API 10 Hz on change, else 1 Hz | Web API, else UDP |
| snapshot | airfoil tables (static) | 485,856 | once a flight | Web API GET |
| rare | the livery path (X-Plane marks it slow to read) | 256 | every 60 s | Web API GET |

Plugin and aircraft datarefs only the Web API lists go with the state tier over the Web API.

## Rates

Settings file `%LOCALAPPDATA%\3DHeat\recorders\xplane\config.json` (written with the defaults on the first run);
the app and `record --own-hz/--ai-hz/--state-hz/--slow-hz/--route` override it.

- `auto` (default): the tier starts at its highest rate. The recorder first measures X-Plane's own frame time
  (`sim/time/framerate_period`) for 3 s with only RPOS and a few values subscribed, then adds the tiers one by one.
  After each, it measures 3 s again; if the frame time grew by more than 5 % (and 0.2 ms), that tier's rate steps
  down (60, 50, 30, 20, 10, 5, 2, 1) and is measured again. The Web API part is measured the same way and noted
  (it has no rate to lower; choose route `udp` with lower rates if it is the slow part).
- a number: that rate, kept (still measured and written into the file).
- Events are taken at the arrival of the first answer showing the change: at most one frame of the tier's rate late.

The recorder writes its own cost into the capture every 10 s: CPU share of its process, datagrams, values and
bytes a second, handling time per datagram (p50/p99/max), X-Plane's median frame time. The converter puts the
summary and every rate decision into the file (footer `acmi` and `match.json` `rates`, `recorder_cost`).

## The capture and the file

While recording, everything received is written as it comes into `%LOCALAPPDATA%\3DHeat\recorders\xplane\captures\
*.xpcap` (zstd chunks closed at least every second; a killed recorder loses under a second). `convert` turns one
capture (one flight) into `<Map>_Flight_<Type>_<date>-<time>-<ICAO>.3dheat`; Map is the airport (from X-Plane's
`earth_aptmeta.dat`) within 10 km of the first position, else `unknown-map`; Type `Single-Player`, or
`unknown-type` in an X-Plane network session. After a good conversion the capture is deleted
(`keep_captures: true` keeps it): the `raw` member holds every byte of it.

| member | content |
|---|---|
| table | the Tacview table: own aircraft at every RPOS answer (IAS, TAS, Mach, AOA, AOS, AGL, g, Throttle, EngineRPM, FuelWeight, FuelFlowWeight, AirBrakes, Flaps, LandingGear, Tailhook, OnGround, Health, QNH, WindSpeed, WindDirection, lights, squawk, transponder mode, failed systems, fire, engine health ...), every other aircraft at every AI frame with every value X-Plane gives for it (type, flight id, mode S id, squawk, transponder mode, threat, team, lights, gear, flaps, slats, speed brake, wing sweep, throttle, on ground, speed, track, vertical speed, wake data, multiplayer controls), weapons in flight, and the events |
| flight | every own-tier element at every frame (wide, one column per element) |
| props | every other element as a change: Time, Key, Value, Text |
| strings | the keys: each dataref's first key, length, type, units, tier, route, description, source |
| units | one row per aircraft life |
| events | recorder notes (baseline, rate decisions, Web API, quiet, restarts) and cost samples |
| raw | every capture record whole |
| match | match.json (`heat3d-sim-recording` v1): airport, aircraft, rates, recorder cost, coverage |

Events (table rows with `Event`): `spawn`/`despawn` (other aircraft entering/leaving X-Plane's list), `takeoff`,
`landing` (touchdown vertical speed and g), `crash`, `reset`, `failure` (with the cause: the armed mode it came from
- random, set time, speed, altitude, key - or set directly; plus over-G/Vne/Vfe/Vle at that moment),
`failure_armed`, `repaired`, `fire`/`fire_out` per engine, `damage` (engine health), `launch`/`weapon_end`,
`command` (begin and end of every X-Plane command, Web API), `state` (every annunciator, warning flag, switch,
transponder, pause, replay, sim speed change of the own aircraft; gear/flaps/speed brake up-moving-down, transponder,
squawk, threat, lights, team, type and flight id changes of the others).

## Not exposed by X-Plane (no route has them)

AI flight phase, intent, route or damage; damage per part (X-Plane has failures, not a damage model); the own FMS
plan's legs (only the datarefs that exist: GPS destination, CDU text lines). Doubles over UDP come as 32-bit floats
(about 1 m in latitude/longitude); the own position comes as doubles (RPOS) and state/slow doubles whole over the
Web API.

## A plugin as a follow-up (not built)

A small XPLM plugin (C, X-Plane SDK) inside X-Plane could add: the FMS plan's legs (`XPLMGetFMSEntryInfo`),
every value read exactly once per frame at the frame's own sim time (instead of arrival time), doubles at full
precision for every dataref, arrays read in one call, the loaded aircraft's file path without the slow dataref,
and a cost far below the UDP stream's. It would still only read. It is worth building if the measured cost of the
UDP route is too high on real flights.

## Tests

`python -m pytest -p no:cacheprovider` (synthetic only: a DataRefs.txt written by the tests, made-up datagrams, a
fake X-Plane on localhost for UDP and the Web API). `python tools/bench_convert.py --xplane <X-Plane 12>` builds a
capture at the full default rates from the install's own DataRefs.txt and converts it (size and speed).
