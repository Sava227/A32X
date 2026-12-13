"""Small OBJ8 writer: batches grouped by animation chain, lamp, visibility and manipulator."""
from __future__ import annotations

from dataclasses import dataclass, field
from pathlib import Path

import numpy as np


@dataclass(frozen=True)
class Level:
    """One ANIM block: a stable key (for grouping) and the OBJ8 commands inside it."""
    key: str
    lines: tuple


@dataclass
class Batch:
    levels: tuple              # outermost first
    attrs: tuple               # ATTR lines applied around TRIS
    positions: list = field(default_factory=list)
    normals: list = field(default_factory=list)
    uvs: list = field(default_factory=list)
    tris: list = field(default_factory=list)
    count: int = 0


class Obj:
    def __init__(self, texture=None, normal=None, lit=None, header=()):
        self.texture, self.normal, self.lit = texture, normal, lit
        self.header = list(header)
        self.batches: dict[tuple, Batch] = {}

    def add(self, levels, attrs, pos, nrm, uv, tris):
        if not len(tris):
            return
        levels, attrs = tuple(levels), tuple(attrs)
        key = (tuple(l.key for l in levels), attrs)
        b = self.batches.get(key)
        if b is None:
            b = self.batches[key] = Batch(levels, attrs)
        used, inverse = np.unique(tris, return_inverse=True)
        b.positions.append(pos[used])
        b.normals.append(nrm[used])
        b.uvs.append(uv[used])
        b.tris.append(inverse.reshape(-1, 3) + b.count)
        b.count += len(used)

    @property
    def triangles(self) -> int:
        return sum(len(t) for b in self.batches.values() for t in b.tris)

    def write(self, path: Path):
        ordered = sorted(self.batches.values(), key=lambda b: (tuple(l.key for l in b.levels), b.attrs))
        vertices, indices, ranges, base = [], [], [], 0
        for b in ordered:
            pos, nrm, uv = np.concatenate(b.positions), np.concatenate(b.normals), np.concatenate(b.uvs)
            data = np.round(np.column_stack([pos, nrm, uv]), 4)
            data[:, 3:6] = np.round(data[:, 3:6], 3)
            unique, inverse = np.unique(data, axis=0, return_inverse=True)
            tris = inverse.reshape(-1)[np.concatenate(b.tris)]
            vertices.append(unique)
            # MSFS meshes already wind clockwise, the same front face as X-Plane
            indices.append(tris.reshape(-1) + base)
            ranges.append((b, sum(len(i) for i in indices[:-1]), tris.size))
            base += len(unique)
        vt = np.concatenate(vertices) if vertices else np.zeros((0, 8))
        idx = np.concatenate(indices) if indices else np.zeros(0, int)

        with open(path, 'w', buffering=1 << 20) as f:
            f.write('I\n800\nOBJ\n\n')
            if self.texture:
                f.write(f'TEXTURE {self.texture}\n')
            if self.lit:
                f.write(f'TEXTURE_LIT {self.lit}\n')
            if self.normal:
                f.write(f'TEXTURE_NORMAL {self.normal}\nNORMAL_METALNESS\n')
            for line in self.header:
                f.write(line + '\n')
            f.write(f'POINT_COUNTS {len(vt)} 0 0 {len(idx)}\n\n')
            for row in vt.tolist():
                f.write('VT %g %g %g %g %g %g %g %g\n' % tuple(row))
            tens = len(idx) // 10 * 10
            for row in idx[:tens].reshape(-1, 10).tolist():
                f.write('IDX10 %d %d %d %d %d %d %d %d %d %d\n' % tuple(row))
            for i in idx[tens:].tolist():
                f.write(f'IDX {i}\n')
            f.write('\n')
            self._commands(f, ranges)

    @staticmethod
    def _commands(f, ranges):
        open_levels: list[Level] = []
        state: tuple = ()
        for batch, start, count in ranges:
            keep = 0
            while (keep < len(open_levels) and keep < len(batch.levels)
                   and open_levels[keep].key == batch.levels[keep].key):
                keep += 1
            changed = keep != len(open_levels) or keep != len(batch.levels) or batch.attrs != state
            if changed and state:
                for line in reset(state):
                    f.write(line + '\n')
                state = ()
            while len(open_levels) > keep:
                open_levels.pop()
                f.write('ANIM_end\n')
            for level in batch.levels[keep:]:
                f.write('ANIM_begin\n')
                for line in level.lines:
                    f.write(line + '\n')
                open_levels.append(level)
            if batch.attrs != state:
                for line in batch.attrs:
                    f.write(line + '\n')
                state = batch.attrs
            f.write(f'TRIS {start} {count}\n')
        for line in reset(state):
            f.write(line + '\n')
        for _ in open_levels:
            f.write('ANIM_end\n')


def reset(attrs: tuple) -> list[str]:
    out = []
    for line in attrs:
        word = line.split()[0]
        if word == 'ATTR_light_level':
            out.append('ATTR_light_level_reset')
        elif word == 'ATTR_no_cull':
            out.append('ATTR_cull')
        elif word == 'ATTR_cockpit_device':
            out.append('ATTR_no_cockpit')
        elif word == 'ATTR_draw_disable':
            out.append('ATTR_draw_enable')
        elif word == 'ATTR_poly_os':
            out.append('ATTR_poly_os 0')
        elif word == 'ATTR_no_blend':
            out.append('ATTR_blend')
        elif word.startswith('ATTR_manip') and 'ATTR_manip_none' not in out:
            out.append('ATTR_manip_none')
    return out


def decimate(pos, nrm, uv, tris, cell: float, uv_bins: int = 8):
    """Vertex clustering; vertices in different texture regions stay apart."""
    key = np.column_stack([np.floor(pos / cell), np.floor(uv * uv_bins)]).astype(np.int64)
    _, first, inverse = np.unique(key, axis=0, return_index=True, return_inverse=True)
    t = inverse.reshape(-1)[tris]
    t = t[(t[:, 0] != t[:, 1]) & (t[:, 1] != t[:, 2]) & (t[:, 0] != t[:, 2])]
    if len(t):
        _, keep = np.unique(np.sort(t, axis=1), axis=0, return_index=True)
        t = t[np.sort(keep)]
    return pos[first], nrm[first], uv[first], t
