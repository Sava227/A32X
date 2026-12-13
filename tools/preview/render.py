#!/usr/bin/env python3
"""Offline preview of the converted aircraft: evaluates OBJ8 animations and renders PNGs."""
from __future__ import annotations

import argparse
import ctypes
import json
import subprocess
from pathlib import Path

import numpy as np
from PIL import Image

Image.MAX_IMAGE_PIXELS = None


def rotation(axis, degrees):
    a = np.asarray(axis, float)
    a = a / (np.linalg.norm(a) or 1)
    r = np.radians(degrees)
    k = np.array([[0, -a[2], a[1]], [a[2], 0, -a[0]], [-a[1], a[0], 0]])
    m = np.eye(4)
    m[:3, :3] = np.eye(3) + np.sin(r) * k + (1 - np.cos(r)) * (k @ k)
    return m


def translation(v):
    m = np.eye(4)
    m[:3, 3] = v
    return m


def interpolate(keys, x):
    xs = [k[0] for k in keys]
    if x <= xs[0]:
        return np.asarray(keys[0][1:], float)
    if x >= xs[-1]:
        return np.asarray(keys[-1][1:], float)
    i = int(np.searchsorted(xs, x, 'right')) - 1
    f = (x - xs[i]) / ((xs[i + 1] - xs[i]) or 1)
    return np.asarray(keys[i][1:], float) * (1 - f) + np.asarray(keys[i + 1][1:], float) * f


class Obj:
    def __init__(self, path: Path):
        self.texture = None
        self.lines = path.read_text().splitlines()
        vt, idx = [], []
        self.commands = []
        for line in self.lines:
            p = line.split()
            if not p:
                continue
            if p[0] == 'VT':
                vt.append([float(x) for x in p[1:9]])
            elif p[0] in ('IDX', 'IDX10'):
                idx.extend(int(x) for x in p[1:])
            elif p[0] == 'TEXTURE':
                self.texture = path.parent / p[1]
            elif p[0].startswith(('ANIM', 'ATTR')) or p[0] == 'TRIS':
                self.commands.append(p)
        self.vt = np.array(vt, np.float32) if vt else np.zeros((0, 8), np.float32)
        self.idx = np.array(idx, np.int64)

    def triangles(self, datarefs: dict, clicks: bool = False):
        """(vertex array (n,3,8) in model space, cull flag per group, device id) for the given datarefs."""
        stack = [(np.eye(4), False)]
        matrix, hidden = np.eye(4), False
        cull, draw, device = True, True, None
        keys, key_kind, key_axis, key_ref = [], None, None, None
        value = lambda ref: datarefs.get(ref, 0.0)
        for p in self.commands:
            c = p[0]
            if c == 'ANIM_begin':
                stack.append((matrix.copy(), hidden))
            elif c == 'ANIM_end':
                matrix, hidden = stack.pop()
            elif c == 'ANIM_trans':
                a, b = np.array(p[1:4], float), np.array(p[4:7], float)
                v1, v2 = float(p[7]), float(p[8])
                f = 0.0 if v1 == v2 else np.clip((value(p[9]) - v1) / (v2 - v1), 0, 1)
                matrix = matrix @ translation(a + (b - a) * f)
            elif c in ('ANIM_trans_begin', 'ANIM_rotate_begin'):
                keys, key_kind = [], c
                key_ref = p[-1]
                key_axis = [float(x) for x in p[1:4]] if c == 'ANIM_rotate_begin' else None
            elif c in ('ANIM_trans_key', 'ANIM_rotate_key'):
                keys.append([float(x) for x in p[1:]])
            elif c == 'ANIM_trans_end':
                matrix = matrix @ translation(interpolate(keys, value(key_ref)))
            elif c == 'ANIM_rotate_end':
                matrix = matrix @ rotation(key_axis, interpolate(keys, value(key_ref))[0])
            elif c in ('ANIM_hide', 'ANIM_show'):
                if float(p[1]) <= value(p[3]) <= float(p[2]):
                    hidden = c == 'ANIM_hide'
            elif c == 'ATTR_no_cull':
                cull = False
            elif c == 'ATTR_cull':
                cull = True
            elif c == 'ATTR_draw_disable':
                draw = False
            elif c == 'ATTR_draw_enable':
                draw = True
            elif c == 'ATTR_cockpit_device':
                device = p[1]
            elif c == 'ATTR_no_cockpit':
                device = None
            elif c == 'TRIS' and (draw or clicks) and not hidden:
                start, count = int(p[1]), int(p[2])
                v = self.vt[self.idx[start:start + count]].reshape(-1, 3, 8).astype(float)
                v[..., :3] = v[..., :3] @ matrix[:3, :3].T + matrix[:3, 3]
                v[..., 3:6] = v[..., 3:6] @ matrix[:3, :3].T
                yield v, cull, device


class Scene:
    def __init__(self, aircraft: Path, build: Path):
        self.aircraft = aircraft
        build.mkdir(parents=True, exist_ok=True)
        lib = build / 'raster.dylib'
        source = Path(__file__).with_name('raster.c')
        if not lib.exists() or lib.stat().st_mtime < source.stat().st_mtime:
            subprocess.run(['clang', '-O3', '-shared', '-fPIC', str(source), '-o', str(lib)], check=True)
        self.lib = ctypes.CDLL(str(lib))
        self.manifest = json.loads((aircraft / 'objects/manifest.json').read_text())['objects']
        self.objects: dict[str, Obj] = {}
        self.textures: dict[Path, np.ndarray] = {}

    def texture(self, path):
        if path not in self.textures:
            if path is None:
                self.textures[path] = np.full((4, 4, 4), 255, np.uint8)
            else:
                img = Image.open(path).convert('RGBA')
                if img.width > 2048:
                    img = img.resize((2048, img.height * 2048 // img.width), Image.BOX)
                self.textures[path] = np.ascontiguousarray(np.asarray(img))
        return self.textures[path]

    def render(self, out: Path, roles, eye, target, fov, datarefs=None, size=(1600, 900), devices=None):
        datarefs = datarefs or {}
        width, height = size
        eye, target = np.array(eye, float), np.array(target, float)
        forward = target - eye
        forward /= np.linalg.norm(forward)
        right = np.cross(forward, [0, 1, 0])
        right /= np.linalg.norm(right)
        up = np.cross(right, forward)
        view = np.array([right, up, -forward])
        focal = width / 2 / np.tan(np.radians(fov) / 2)
        sun = np.array([0.3, 0.8, -0.5])
        sun /= np.linalg.norm(sun)
        rgb = np.full((height, width, 3), (150, 170, 190), np.uint8)
        zbuf = np.zeros((height, width), np.float32)
        ptr = lambda a, t=ctypes.c_float: a.ctypes.data_as(ctypes.POINTER(t))
        for entry in self.manifest:
            if entry['role'] not in roles:
                continue
            obj = self.objects.get(entry['file'])
            if obj is None:
                obj = self.objects[entry['file']] = Obj(self.aircraft / entry['file'])
            for tris, cull, device in obj.triangles(datarefs, entry['role'] == 'cockpit_controls'):
                if entry['role'] == 'cockpit_controls':      # click areas, shown translucent
                    tex = np.tile(np.array((255, 40, 40, 110), np.uint8), (4, 4, 1))
                elif device and self.screens and (self.screens / f'{device[5:]}.png').exists():
                    tex = self.texture(self.screens / f'{device[5:]}.png')     # a frame from the display host
                elif device:
                    colour = np.array((devices or {}).get(device, (20, 90, 60, 255)), np.uint8)
                    tex = np.tile(colour, (4, 4, 1))
                else:
                    tex = self.texture(obj.texture)
                cam = np.ascontiguousarray((tris[..., :3] - eye) @ view.T, np.float32)
                uv = np.ascontiguousarray(tris[..., 6:8], np.float32)
                n = tris[:, :, 3:6].mean(1)
                n /= np.maximum(np.linalg.norm(n, axis=1, keepdims=True), 1e-6)
                shade = np.ascontiguousarray(0.62 + 0.5 * np.clip(n @ sun, 0, 1), np.float32)
                if device:
                    shade[:] = 1
                self.lib.raster(len(tris), ptr(cam), ptr(uv), ptr(shade), ptr(tex, ctypes.c_uint8),
                                tex.shape[1], tex.shape[0], ctypes.c_float(focal), width, height,
                                ptr(zbuf), ptr(rgb, ctypes.c_uint8), int(cull))
        Image.fromarray(rgb).save(out)


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument('aircraft', type=Path)
    ap.add_argument('out', type=Path)
    ap.add_argument('--build', type=Path, default=Path.home() / 'Library/Caches/A32X-build/preview')
    ap.add_argument('--screens', type=Path, help='folder of <device>.png frames to show on the cockpit screens')
    args = ap.parse_args()
    args.out.mkdir(parents=True, exist_ok=True)
    scene = Scene(args.aircraft, args.build)
    scene.screens = args.screens
    exterior = ('exterior', 'exterior_glass')
    cockpit = ('cockpit',)
    down = {f'sim/flightmodel2/gear/deploy_ratio[{i}]': 1.0 for i in range(3)}
    scene.render(args.out / 'quarter.png', exterior, (-32, 9, -38), (0, 0.5, -1), 46, down)
    scene.render(args.out / 'side.png', exterior, (-62, 1.5, -3), (0, 1.0, -3), 36, down)
    moved = {**down, 'sim/flightmodel2/controls/flap1_deploy_ratio': 1.0, 'sim/flightmodel2/controls/slat1_deploy_ratio': 1.0,
             'sim/flightmodel/controls/lail1def': 20.0, 'sim/flightmodel/controls/rail1def': -20.0,
             'sim/flightmodel/controls/lsplrdef': 45.0, 'sim/flightmodel/controls/rsplrdef': 45.0,
             'sim/flightmodel2/engines/thrust_reverser_deploy_ratio[0]': 1.0,
             'sim/flightmodel2/misc/door_open_ratio[0]': 1.0, 'sim/flightmodel2/misc/door_open_ratio[2]': 1.0}
    scene.render(args.out / 'moved.png', exterior, (-30, 14, 30), (0, 0, 0), 48, moved)
    scene.render(args.out / 'retracted.png', exterior, (-30, -9, -30), (0, 0, -3), 46, {})
    eye = (-0.53, 2.12, -11.05)
    scene.render(args.out / 'cockpit.png', cockpit, eye, (eye[0], eye[1] - 0.32, eye[2] - 1), 90, {})
    scene.render(args.out / 'cockpit_over.png', cockpit, (0, 2.0, -10.6), (0, 2.75, -11.45), 95, {})
    scene.render(args.out / 'cockpit_ped.png', cockpit, (0, 2.45, -10.85), (0, 1.2, -11.5), 75, {})
    clicks = cockpit + ('cockpit_controls',)
    scene.render(args.out / 'clicks_panel.png', clicks, eye, (eye[0] + 0.5, eye[1] - 0.45, eye[2] - 1), 75, {})
    scene.render(args.out / 'clicks_ped.png', clicks, (0, 2.45, -10.85), (0, 1.2, -11.5), 75, {})
    scene.render(args.out / 'clicks_over.png', clicks, (0, 2.0, -10.6), (0, 2.75, -11.45), 95, {})


if __name__ == '__main__':
    main()
