# A32XDisplays

FlyByWire's compiled A32NX instruments on X-Plane 12 cockpit devices (arm64 macOS).

- `src/plugin.c`: the X-Plane plugin. Creates the devices of `config/displays.json`, feeds variables from
  the provider API (`../include/a32x_api.h`), passes H events and the comm bus, draws the frames.
- `src/host.m`: `a32x-display-host`, the WebKit process that runs the instruments off screen.
- `src/shared.h`: the shared memory between the two.
- `js/shim.js`: the MSFS JavaScript environment. `js/navdata.py`: facility data from X-Plane's navigation
  files (`Custom Data` first, then default data), read at run time and never copied.
- `import_html.py`: copies the needed `html_ui` files from an installed FlyByWire package.

## Build and install

    python3 -I native/displays/build.py

Needs the Xcode command line tools, the X-Plane SDK 4.1+ (`--sdk` or `XPLM_SDK`) and the FlyByWire package
(`--package`). Installs `plugins/A32XDisplays/` into the aircraft; the imported `html/` is not committed.

## Test without the simulator

    python3 -I native/displays/build.py --no-install --test
    python3 -I native/displays/test/scenario.py climb.json
    ~/Library/Caches/A32X-build/displays/a32x-display-host --test <html> <out> --vars climb.json

The first writes `harness`, which runs the plugin against a stand-in simulator and provider with the real
display host and saves one PNG per device (usage at the top of `test/harness.c`).

## In the simulator

Commands `a32x/displays/popup_<name>` and Plugins > A32X Displays open the screens as popups. Typing into
the MCDU popup (click it first) presses the captain's keys. The flyPad is switched on by clicking it.
Logs: `Log.txt` (lines starting `A32XDisplays:`) and `plugins/A32XDisplays/display-host.log`.
Persisted instrument settings: `Output/preferences/A32XDisplays.json`.

## Variables the pages expect from the provider or cockpit

Without these the named screen looks dead or wrong: `L:A32NX_OVHD_INTLT_ANN = 1` (0 is lamp test: all 8s
on the FCU), `L:A32NX_RMP_L/R_TOGGLE_SWITCH = 1` and `L:A32NX_RMP_L/R_SELECTED_MODE` (radio panels),
`A:LIGHT POTENTIOMETER:n` above zero (87 to 93 for the FCU and display units).
