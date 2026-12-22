# 3DHeat X-Plane

A read-only flight recorder for X-Plane 12 that writes `.3dheat` match files for the
[3DHeat](https://github.com/Holdi601/3DHeat) viewer: every dataref X-Plane has, every other aircraft it lists for
its whole life, failures with their cause, crashes, fire, takeoffs and landings, pilot commands, weather and the
recorder's own cost.

- Reads only: X-Plane's UDP interface (RREF/RPOS requests) and its local Web API (GET and subscriptions).
- The list of values comes from the install's own `DataRefs.txt` at every start: new X-Plane versions need no update.
- Settable rates (app or `config.json`), "auto" by default: as fast as X-Plane's frame time allows.

In X-Plane: **Settings > Network > turn on "Accept incoming connections"**.

    pip install .
    heat3d-xplane record --watch      # or start the app: heat3d-xplane-app
    heat3d-xplane status

Details: [docs/recorder.md](docs/recorder.md).

Not affiliated with or endorsed by Laminar Research. MIT licence.
