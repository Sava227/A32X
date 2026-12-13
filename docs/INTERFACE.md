# Interfaces between the parts

Parts: `tools/convert` (models, textures, cockpit behaviours), `tools/acf` (flight model),
`native/systems` (plugin A32XSystems: FlyByWire WASM modules, simvars, cockpit logic),
`native/displays` (plugin A32XDisplays: FlyByWire HTML instruments).

## Aircraft folder
`X-Plane 12/Aircraft/A32X-XP12/`
- `a320neo.acf` (+ `a320neo_prefs.txt`, vrconfig, icons)
- `objects/*.obj`, `objects/tex/*.dds`, `objects/manifest.json`
- `plugins/A32XSystems/{mac_x64/A32XSystems.xpl, cockpit.json, lvars.txt, msfs/}`
- `plugins/A32XDisplays/{mac_x64/A32XDisplays.xpl, mac_x64/a32x-display-host, displays.json, html/}`

`msfs/` and `html/` are copied from the user's own FlyByWire package by the import step. They are not committed.

## Coordinates
OBJ (x right, y up, z aft, metres) = (-gltf_x, gltf_y, -gltf_z). Origin = MSFS model origin (datum).
Every object is attached in the ACF at (0,0,0) with no rotation, and the ACF reference point is the same origin.
MSFS flight_model positions (longitudinal +fwd, lateral +right, vertical +up, feet) relative to the datum therefore
become X-Plane x = lateral, y = vertical, z = -longitudinal (before checking against the mesh).

## objects/manifest.json
`{"objects":[{"file":"objects/x.obj","role":"exterior|exterior_glass|cockpit|cockpit_controls|cabin"}]}`
Attach in this order. `cockpit_controls` holds the manipulators (the cockpit-object flag).

## cockpit.json (written by the converter, read by A32XSystems)
```
{"anims":[{"id":"x","rpn":"(L:...) 100 *","speed":0}],     dataref a32x/anim/x  (0..100, speed = units/s, 0 = instant)
 "lamps":[{"id":"x","rpn":"..."}],                         dataref a32x/lamp/x  (0..1)
 "commands":[{"id":"x","label":"...","down":"rpn","up":"rpn","hold":"rpn"}]}   command a32x/cockpit/x
```
RPN is MSFS gauge code. `>K:` events and `>L:` writes act on the simulation; `>H:` events go to the displays.
All datarefs and commands in cockpit.json are registered in XPluginStart, before the objects load.
L:vars are published as writable float datarefs `a32x/L/<NAME>` (characters outside [A-Za-z0-9_] become `_`),
pre-registered from `lvars.txt`.

## Screens
`config/displays.json` lists the devices. The converter maps each screen mesh to
`ATTR_cockpit_device <id> ...` with UV (0,0) = bottom-left of the screen. A32XDisplays creates the devices.

## Plugin API
`native/include/a32x_api.h`: A32XDisplays asks A32XSystems (signature `sava227.a32x.systems`) for simvar access.
