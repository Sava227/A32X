#!/usr/bin/env python3
"""FlyByWire A32NX (MSFS) -> X-Plane 12 OBJ8 objects, DDS textures, cockpit.json and manifest."""
from __future__ import annotations

import argparse
import json
import re
import shutil
import subprocess
from pathlib import Path

import numpy as np

from anim import Motion, delta, lines, origin, to_xp
from behaviors import Behaviors
from controls import Controls, ident
from gltf import Gltf
from obj8 import Level, Obj, decimate
from textures import Textures

MODEL = 'SimObjects/AirPlanes/FlyByWire_A320_NEO/model'

# cockpit materials that show a live instrument -> avionics device of the displays plugin
SCREENS = {'PFD_L': 'a32x_pfd_l', 'ND_L': 'a32x_nd_l', 'ECAM_EWD': 'a32x_ewd', 'ECAM_SD': 'a32x_sd',
           'PFD_R': 'a32x_pfd_r', 'ND_R': 'a32x_nd_r', 'SCREEN_ISIS': 'a32x_isis', 'SCREEN_CLOCK': 'a32x_clock',
           'DCDU': 'a32x_dcdu', 'MCDU': 'a32x_mcdu', 'FCU': 'a32x_fcu', 'RMP': 'a32x_rmp', 'XPDR': 'a32x_xpdr',
           'RTPI': 'a32x_rtpi', 'BAT': 'a32x_bat', 'EFB': 'a32x_efb'}

SKIP_MATERIAL = re.compile(r'^(Collision|MouseCollision|INVISIBLE_NODE|OCCLUDER|FROST|FROST_BLAST|Chocks Texture|'
                           r'CONE|\$RegistrationNumber|glTFValidator.*|PROP_SLOW|PLASTICGLASS.*|ShittyGlass|'
                           r'DisplayGlass|A32NX_FCU_GLASS|windshield|Paper|PRINT|PrintTorn|PRINT_STATIC)$')
# frosted/wiped variants and the ground service equipment MSFS parks next to the aircraft
SKIP_NODE = re.compile(r'(_blurred|_FROSTED|_WIPED$|Frost|^GROUND_|^CHOCKS_|^CONE_)', re.I)
GLASS = re.compile(r'^(WINDSHIELD|windshield_fbw|A32NX_BROWN_GLASS)$')
# large or invisible cabin-comfort hotspots that would only get in the way of the mouse
SKIP_CLICK = re.compile(r'^(PAPER_|COCKPIT_SEAT|COCKPIT_COFFEE)|ARMREST')
BIG_TEXTURES = re.compile(r'(LIVERY|FUSELAGE|WINGS_ALB|FBW_INPUTS|DECALSTEXT|OVERHEAD|PEDESTAL|INPUTS0|FCU_PANEL)', re.I)
ND = 'sim/flightmodel2/'
# gear clips: first half = retracted -> extended, second half = strut compression
GEAR_CLIPS = {'c_gear': (0, 0.33), 'c_gear_door1': (0, 0.33), 'c_gear_door2': (0, 0.33),
              'c_wheel_base-decal-anim': (0, 0.33), 'l_gear': (1, 0.40), 'l_gear_door': (1, 0.40),
              'r_gear': (2, 0.40), 'r_gear_door': (2, 0.40)}
CD = 'sim/flightmodel/controls/'


class Converter:
    def __init__(self, package: Path, out: Path, tool: Path):
        self.package, self.out = package, out
        self.textures = Textures(package, out / 'objects/tex', tool)
        behaviors = Behaviors(package)
        behaviors.load(package / 'ModelBehaviorDefs/A32NX/Interior/A32NX_Interior_Includes.xml')
        leaves = behaviors.run(package / MODEL / 'A320_NEO_INTERIOR.xml')
        self.controls = Controls()
        self.controls.collect(behaviors, leaves)
        self.manifest: list[dict] = []
        self.report: list[str] = []
        self.written: set[str] = set()

    # ---- animation bindings: clip -> [(dataref, value at each motion sample)]
    def exterior_binding(self, clip: str, m: Motion):
        s, angle = m.s, m.angle
        side = 1 if clip.startswith(('r_', 'r')) else 0
        low = clip.lower()
        doors = {'door_passenger': 0, 'decals_door_fwd-anim': 0, 'ribbbons_door-fwd-anim': 0,
                 'door_rear': 1, 'decals_door_rear': 1, 'ribbons_door-rear-anim': 1,
                 'door_cargo': 2, 'decals_cargodoor_fwdridge': 2, 'decals_cargodoor_fwd': 2,
                 'ribbons_cargo-anim': 2, 'ch_moving_anim': 2}
        if low in doors:
            return [(f'{ND}misc/door_open_ratio[{doors[low]}]', s)]
        if low == 'c_wheel':
            return [(f'{ND}gear/tire_steer_actual_deg[0]', -angle)]
        if low in ('c_tire_anim', 'l_tire_anim', 'r_tire_anim'):
            return [(f"{ND}gear/tire_rotation_angle_deg[{'clr'.index(low[0])}]", s * 360)]
        if low in ('n1_1_anim', 'n1_2_anim'):
            return [(f'{ND}engines/engine_rotation_angle_deg[{int(low[3]) - 1}]', s * 360)]
        if 'flap_percent' in low:
            return [(f'{ND}controls/flap1_deploy_ratio', s)]
        if 'slat_percent' in low:
            return [(f'{ND}controls/slat1_deploy_ratio', s)]
        if 'aileron_percent' in low:
            return [(f"{CD}{'rail1def' if side else 'lail1def'}", angle)]
        if 'elevator_percent' in low:
            return [(f'{CD}hstab{side + 1}_elv1def', angle)]
        if low == 'rudder_percent_key':
            return [(f'{CD}vstab1_rud1def', angle)]
        if 'spoiler' in low:
            return [(f"{CD}{'rsplrdef' if side else 'lsplrdef'}", -angle),
                    (f'{ND}controls/speedbrake_ratio', -angle / 30.0)]
        if low.startswith('trim'):
            return [(f'{ND}controls/elevator_trim', 2 * s - 1)]
        if low.startswith('thrust_rev'):
            return [(f'{ND}engines/thrust_reverser_deploy_ratio[{int(low[-1]) - 1}]', s)]
        return []

    def interior_binding(self, g: Gltf, node: int, clip: str, m: Motion):
        low = clip.lower()
        s = m.s
        if low in ('flaps_lever', 'lever_speed_brake', 'lever_landing_gear'):
            start, end = self.tip(g, node, m, 0.0), self.tip(g, node, m, 1.0)
            if low == 'flaps_lever':        # forward = up (0), aft = full
                return [('sim/cockpit2/controls/flap_ratio', s if end[2] > start[2] else 1 - s)]
            if low == 'lever_speed_brake':  # forward = retracted, aft = full
                return [('sim/cockpit2/controls/speedbrake_ratio', s if end[2] > start[2] else 1 - s)]
            return [('sim/cockpit2/controls/gear_handle_down', s if end[1] < start[1] else 1 - s)]
        if low == 'lever_parking_brake':
            return [('sim/cockpit2/controls/parking_brake_ratio', s)]
        if low.startswith('lever_trimtab'):
            return [('sim/cockpit2/controls/elevator_trim', 2 * s - 1)]
        entry = self.controls.anims.get(low)
        return [(f"a32x/anim/{entry['id']}", s * 100)] if entry else []

    def tip(self, g: Gltf, node: int, m: Motion, s: float) -> np.ndarray:
        """Where the far end of a lever is at clip position s."""
        pts = self.subtree_points(g, node)
        if pts is None:
            return m.apply(s, m.pivot[None])[0]
        far = pts[np.argsort(np.linalg.norm(pts - m.pivot, axis=1))[-max(1, len(pts) // 20):]].mean(0)
        return m.apply(s, far[None])[0]

    # ---- per-model caches
    def prepare(self, g: Gltf):
        self.children = {i: n.get('children', []) for i, n in enumerate(g.nodes)}
        self.node_points: dict[int, list] = {}
        self.motions: dict[tuple, Motion] = {}
        self.level_cache: dict[int, tuple] = {}

    def subtree_points(self, g: Gltf, node: int, stop: set | None = None):
        out: list = []

        def walk(i, top):
            if not top and stop and i in stop:
                return
            out.extend(self.node_points.get(i, []))
            for c in self.children.get(i, []):
                walk(c, False)

        walk(node, True)
        return np.concatenate(out) if out else None

    def levels(self, g: Gltf, node: int, exterior: bool) -> tuple:
        if node in self.level_cache:
            return self.level_cache[node]
        parent = g.parent.get(node)
        out = list(self.levels(g, parent, exterior)) if parent is not None else []
        name = g.nodes[node].get('name', '')
        lamp = self.controls.node_vis.get(name) if not exterior else None
        if lamp:
            out.append(Level(f'vis:{lamp}', (f'ANIM_hide -1 0.5 a32x/lamp/{lamp}',)))
        for clip in sorted(g.node_anims.get(node, {})):
            if exterior and clip.lower() in GEAR_CLIPS:
                out.extend(self.gear_levels(g, node, clip))
                continue
            motion = self.motions.setdefault((node, clip), Motion(g, node, clip))
            if not motion.moves:
                continue
            bindings = (self.exterior_binding(clip, motion) if exterior
                        else self.interior_binding(g, node, clip, motion))
            for k, (dataref, values) in enumerate(bindings):
                body = lines(motion, np.asarray(values, float), dataref)
                if body:
                    out.append(Level(f'{node}:{clip}:{k}', tuple(body)))
        self.level_cache[node] = tuple(out)
        return self.level_cache[node]

    def gear_levels(self, g: Gltf, node: int, clip: str) -> list:
        index, travel = GEAR_CLIPS[clip.lower()]
        pivot = origin(g, node)
        out = []
        down = delta(g, node, clip, 0.5)
        for part, s, matrices, dataref, scale in (
                ('deploy', np.linspace(0, 0.5, 21), None, f'{ND}gear/deploy_ratio[{index}]', 2.0),
                ('strut', np.linspace(0.5, 1, 11), np.linalg.inv(down),
                 f'{ND}gear/tire_vertical_deflection_mtr[{index}]', 2.0 * travel)):
            mats = [delta(g, node, clip, v) for v in s]
            if matrices is not None:
                mats = [matrices @ m for m in mats]
            motion = Motion.from_matrices(s, mats, pivot)
            if not motion.moves:
                continue
            values = s * scale if part == 'deploy' else (s - 0.5) * scale
            body = lines(motion, values, dataref)
            if body:
                out.append(Level(f'{node}:{clip}:{part}', tuple(body)))
        return out

    def lamp_of(self, g: Gltf, node: int):
        for i in reversed(g.chain(node)):
            lamp = self.controls.node_lamp.get(g.nodes[i].get('name', ''))
            if lamp:
                return lamp
        return None

    # ---- materials
    def texture_set(self, material: dict, exterior: bool):
        pbr = material.get('pbrMetallicRoughness', {})
        images = self.gltf.doc.get('images', [])
        textures = self.gltf.doc.get('textures', [])

        def uri(slot):
            if not slot:
                return None
            t = textures[slot['index']]
            source = t.get('source', t.get('extensions', {}).get('MSFT_texture_dds', {}).get('source'))
            return images[source]['uri'] if source is not None else None

        name = material.get('name', 'material')
        base, comp = uri(pbr.get('baseColorTexture')), uri(pbr.get('metallicRoughnessTexture'))
        normal, emissive = uri(material.get('normalTexture')), uri(material.get('emissiveTexture'))
        factor = pbr.get('baseColorFactor')
        big = bool(BIG_TEXTURES.search(base or name))
        size = 4096 if big else 2048
        blend = material.get('alphaMode') == 'BLEND'
        if GLASS.match(name):
            tint = {'A32NX_BROWN_GLASS': [0.25, 0.16, 0.1, 0.35]}.get(name, [0.08, 0.1, 0.12, 0.10])
            return (self.textures.albedo(None, tint, None, 8, True, ident(name)), None, None), True
        albedo = self.textures.albedo(base, factor, comp, size, blend, ident(name))
        nml = None
        if normal or comp:
            nml = self.textures.normal(normal, comp, 2048 if big else 1024,
                                       (float(pbr.get('metallicFactor', 1.0)), float(pbr.get('roughnessFactor', 1.0))))
        factor_e = material.get('emissiveFactor')
        lit = self.textures.lit(emissive, factor_e, size) if emissive else None
        return (albedo, nml, lit), blend

    # ---- one glTF file
    def model(self, filename: str, prefix: str, exterior: bool):
        g = self.gltf = Gltf(self.package / MODEL / filename)
        self.prepare(g)
        parts = []                      # (node, material index, pos, nrm, uv, tris, anchors)
        for i, n in enumerate(g.nodes):
            if 'mesh' not in n or SKIP_NODE.search(n.get('name', '')):
                continue
            breaker = re.match(r'CB_', n.get('name', ''))
            plug = breaker and 'PLUG' in n.get('name', '')
            for prim in g.meshes[n['mesh']]['primitives']:
                used, tris = g.primitive(prim)
                if not len(tris):
                    continue
                pos, nrm, uv, joints, weights = g.attributes(prim, used)
                pos, nrm, anchors = g.rest_vertices(i, pos, nrm, joints, weights)
                pos, nrm = to_xp(pos), to_xp(nrm)
                if 'skin' not in n and np.linalg.det(g.world(i)[:3, :3]) < 0:
                    tris = tris[:, ::-1]        # mirrored node: the winding mirrors with it
                for a in np.unique(anchors):
                    self.node_points.setdefault(int(a), []).append(pos[anchors == a])
                mat = prim.get('material')
                if mat is None or SKIP_MATERIAL.match(g.materials[mat].get('name', '')):
                    continue
                if breaker:
                    # hundreds of circuit breakers behind the pilots, up to 8k triangles each
                    anchor0 = anchors[0]
                    pos, nrm, uv, tris = decimate(pos, nrm, uv, tris, *((0.0025, 8) if plug else (0.0016, 32)))
                    anchors = np.full(len(pos), anchor0)
                parts.append((i, mat, pos, nrm, uv, tris, anchors))

        objects: dict[tuple, Obj] = {}
        sets: dict[int, tuple] = {}
        screens = Obj()
        screen_uv: dict[str, np.ndarray] = {}
        for i, mat, pos, nrm, uv, tris, anchors in parts:
            material = g.materials[mat]
            name = material.get('name', '')
            flipped = np.column_stack([uv[:, 0], 1.0 - uv[:, 1]])
            screen = None if exterior else SCREENS.get(name)
            if not screen:
                if mat not in sets:
                    sets[mat] = self.texture_set(material, exterior)
                maps, blend = sets[mat]
                role = 'glass' if GLASS.match(name) else 'solid'
                key = (maps, role)
                if key not in objects:
                    objects[key] = Obj(*maps)
            else:
                lo, hi = flipped.min(0), flipped.max(0)
                screen_uv[name] = np.array([lo, hi])
                if lo.min() < -0.01 or hi.max() > 1.01:   # wrapped UVs; a sub-rectangle stays as it is
                    flipped = (flipped - lo) / np.where(hi - lo > 1e-6, hi - lo, 1)

            # one batch per animated node: triangles follow the joint their first vertex uses
            owner = anchors[tris[:, 0]]
            for anchor in np.unique(owner):
                anchor = int(anchor)
                sel = tris[owner == anchor]
                levels = list(self.levels(g, anchor, exterior))
                attrs = []
                if screen:
                    attrs.append(f'ATTR_cockpit_device {screen} 63 14 1')
                    screens.add(levels, attrs, pos, nrm, flipped, sel)
                    continue
                maps, blend = sets[mat]
                if maps[2] and not exterior:
                    lamp = self.lamp_of(g, anchor) or self.lamp_of(g, i)
                    attrs.append(f'ATTR_light_level 0 1 a32x/lamp/{lamp}' if lamp else
                                 'ATTR_light_level 0 1 sim/cockpit2/switches/panel_brightness_ratio[0]')
                if blend and not GLASS.match(name):
                    attrs.append('ATTR_poly_os 2')
                if material.get('doubleSided'):
                    attrs.append('ATTR_no_cull')
                if exterior:
                    node_name = g.nodes[anchor].get('name', '')
                    engine = 1 if pos[sel.reshape(-1), 0].mean() > 0 else 0
                    n1 = f'sim/flightmodel2/engines/N1_percent[{engine}]'
                    if name == 'PROP_BLURRED':
                        levels.append(Level(f'n1blur:{engine}', (f'ANIM_hide -10 45 {n1}',)))
                    elif 'REACTOR_PROP' in node_name:
                        levels.append(Level(f'n1fan:{engine}', (f'ANIM_hide 45 200 {n1}',)))
                objects[(maps, role)].add(levels, attrs, pos, nrm, flipped, sel)

        tag = 'ext' if exterior else 'int'
        for (maps, role), obj in sorted(objects.items(), key=lambda kv: -kv[1].triangles):
            if not obj.triangles:
                continue
            stem = Path(maps[0]).stem if maps[0] else 'plain'
            file = self.unique_file(f'{tag}_{stem}')
            obj.write(self.out / 'objects' / file)
            kind = ('exterior_glass' if role == 'glass' else 'exterior') if exterior else \
                   'cockpit'
            self.manifest.append({'file': f'objects/{file}', 'role': kind})
            self.report.append(f'{file}: {obj.triangles} tris, {len(obj.batches)} batches')
        if screens.triangles:
            screens.write(self.out / 'objects/int_screens.obj')
            self.manifest.append({'file': 'objects/int_screens.obj', 'role': 'cockpit'})
            self.report.append(f'int_screens.obj: {screens.triangles} tris; uv ' +
                               ', '.join(f'{k}={np.round(v, 2).tolist()}' for k, v in screen_uv.items()))
        return g

    def unique_file(self, stem: str) -> str:
        file, i = f'{stem}.obj', 2
        while file in self.written:
            file, i = f'{stem}_{i}.obj', i + 1
        self.written.add(file)
        return file

    # ---- invisible click boxes
    def click_object(self, g: Gltf):
        obj = Obj()
        by_name = {n.get('name'): i for i, n in enumerate(g.nodes)}
        self.controls.prune()
        clickable = {by_name[n] for n in self.controls.clicks if n in by_name}
        missing = [n for n in self.controls.clicks if n not in by_name]

        def box(levels, attr, lo, hi):
            c = np.array([[x, y, z] for x in (lo[0], hi[0]) for y in (lo[1], hi[1]) for z in (lo[2], hi[2])])
            faces = [(0, 1, 3, 2), (4, 6, 7, 5), (0, 4, 5, 1), (2, 3, 7, 6), (0, 2, 6, 4), (1, 5, 7, 3)]
            pos, nrm, tris = [], [], []
            for f in faces:
                q = c[list(f)]
                normal = np.cross(q[1] - q[0], q[2] - q[0])
                normal /= np.linalg.norm(normal) or 1
                base = len(pos)
                pos.extend(q)
                nrm.extend([normal] * 4)
                tris.extend([(base, base + 2, base + 1), (base, base + 3, base + 2)])
            obj.add(levels, ('ATTR_draw_disable', attr), np.array(pos), np.array(nrm),
                    np.zeros((len(pos), 2)), np.array(tris))

        def bounds(node):
            pts = self.subtree_points(g, node, clickable)
            if pts is None:
                centre = to_xp(g.world(node)[:3, 3])
                return centre - 0.008, centre + 0.008
            lo, hi = pts.min(0), pts.max(0)
            middle = (lo + hi) / 2
            half = np.clip((hi - lo) / 2 + 0.0008, 0.004, 0.06)
            return middle - half, middle + half

        def command(cursor, cmd):
            label = self.controls.commands[cmd]['label']
            return f'ATTR_manip_command {cursor} a32x/cockpit/{cmd} {label}'

        for name, click in sorted(self.controls.clicks.items()):
            node = by_name.get(name)
            if node is None or SKIP_CLICK.search(name):
                continue
            parent = g.parent.get(node)
            levels = self.levels(g, parent, False) if parent is not None else ()
            lo, hi = bounds(node)
            if click['kind'] == 'button':
                box(levels, command('button', click['cmd']), lo, hi)
                continue
            y0, y1 = lo[1], hi[1]
            if 'push' in click or 'pull' in click:
                third = (y1 - y0) / 3
                if 'push' in click:
                    box(levels, command('button', click['push']), lo, [hi[0], y0 + third, hi[2]])
                    y0 += third
                if 'pull' in click:
                    box(levels, command('button', click['pull']), [lo[0], y1 - third, lo[2]], hi)
                    y1 -= third
            if 'inc' in click:
                label = self.controls.commands[click['inc']]['label'].rstrip(' +')
                attr = (f"ATTR_manip_command_knob rotate_medium a32x/cockpit/{click['inc']} "
                        f"a32x/cockpit/{click['dec']} {label}")
                box(levels, attr, [lo[0], y0, lo[2]], [hi[0], y1, hi[2]])

        self.native_levers(g, by_name, obj, box, bounds)
        obj.write(self.out / 'objects/int_controls.obj')
        self.manifest.append({'file': 'objects/int_controls.obj', 'role': 'cockpit_controls'})
        self.report.append(f'int_controls.obj: {len(obj.batches)} batches; click nodes missing: {missing}')

    def native_levers(self, g: Gltf, by_name: dict, obj: Obj, box, bounds):
        clips = {}
        for node, anims in g.node_anims.items():
            for clip in anims:
                clips.setdefault(clip.lower(), node)
        drags = {'flaps_lever': ('sim/cockpit2/controls/flap_ratio', 0, 1, 'Flaps'),
                 'lever_speed_brake': ('sim/cockpit2/controls/speedbrake_ratio', 0, 1, 'Speed brake'),
                 'throttle_lever_0': ('sim/cockpit2/engine/actuators/throttle_jet_rev_ratio[0]', -0.45, 1, 'Thrust lever 1'),
                 'throttle_lever_1': ('sim/cockpit2/engine/actuators/throttle_jet_rev_ratio[1]', -0.45, 1, 'Thrust lever 2')}
        toggles = {'lever_landing_gear': ('sim/cockpit2/controls/gear_handle_down', 'Landing gear'),
                   'lever_parking_brake': ('sim/cockpit2/controls/parking_brake_ratio', 'Parking brake')}
        for clip, node in clips.items():
            if clip not in drags and clip not in toggles:
                continue
            parent = g.parent.get(node)
            levels = self.levels(g, parent, False) if parent is not None else ()
            lo, hi = bounds(node)
            if clip in toggles:
                dataref, label = toggles[clip]
                box(levels, f'ATTR_manip_toggle button 1 0 {dataref} {label}', lo, hi)
                continue
            motion = Motion(g, node, next(c for c in g.node_anims[node] if c.lower() == clip))
            start, end = self.tip(g, node, motion, 0.0), self.tip(g, node, motion, 1.0)
            dataref, v0, v1, label = drags[clip]
            if clip in ('flaps_lever', 'lever_speed_brake') and end[2] < start[2]:
                start, end = end, start
            if clip.startswith('throttle') and end[2] > start[2]:
                start, end = end, start          # forward is more thrust
            axis = ' '.join(f'{x:.4f}' for x in (end - start))
            box(levels, f'ATTR_manip_drag_axis hand {axis} {v0} {v1} {dataref} {label}', lo, hi)
        wheel = next((i for c, i in clips.items() if c.startswith('lever_trimtab')), None)
        if wheel is not None:
            lo, hi = bounds(wheel)
            box((), 'ATTR_manip_command_knob rotate_medium sim/flight_controls/pitch_trim_up '
                    'sim/flight_controls/pitch_trim_down Pitch trim wheel', lo, hi)

    def finish(self):
        plugin = self.out / 'plugins/A32XSystems'
        plugin.mkdir(parents=True, exist_ok=True)
        cockpit = self.controls.cockpit_json()
        (plugin / 'cockpit.json').write_text(json.dumps(cockpit, indent=1))
        (self.out / 'objects/manifest.json').write_text(json.dumps({'objects': self.manifest}, indent=1))
        self.report.append(f"cockpit.json: {', '.join(f'{len(v)} {k}' for k, v in cockpit.items())}")
        if self.textures.missing:
            self.report.append(f'missing textures: {sorted(self.textures.missing)}')


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument('package', type=Path, help='flybywire-aircraft-a320-neo community folder')
    ap.add_argument('aircraft', type=Path, help='output X-Plane aircraft folder')
    ap.add_argument('--build', type=Path, default=Path.home() / 'Library/Caches/A32X-build/convert')
    args = ap.parse_args()
    args.build.mkdir(parents=True, exist_ok=True)
    tool = args.build / 'png2dds'
    source = Path(__file__).with_name('png2dds.c')
    if not tool.exists() or tool.stat().st_mtime < source.stat().st_mtime:
        subprocess.run(['clang', '-std=c11', '-O2', str(source), '-o', str(tool), '-lz', '-lm'], check=True)

    objects = args.aircraft / 'objects'
    if objects.exists():
        shutil.rmtree(objects)          # only this converter writes here
    objects.mkdir(parents=True)

    c = Converter(args.package, args.aircraft, tool)
    c.model('A320_NEO_LOD00.gltf', 'ext', exterior=True)
    g = c.model('A320_NEO_INTERIOR_LOD00.gltf', 'int', exterior=False)
    c.click_object(g)
    c.finish()
    print('\n'.join(c.report))


if __name__ == '__main__':
    main()
