"""Turn glTF node animations into OBJ8 ANIM blocks (X-Plane axes: x right, y up, z aft)."""
from __future__ import annotations

import numpy as np

from gltf import Gltf

FLIP = np.diag([-1.0, 1.0, -1.0, 1.0])  # 180 degrees about +y: glTF -> OBJ8


def to_xp(points: np.ndarray) -> np.ndarray:
    return points * np.array([-1.0, 1.0, -1.0])


def delta(g: Gltf, node: int, anim: str, s: float) -> np.ndarray:
    """Model-space transform that moves rest geometry under `node` to clip position s."""
    p = g.parent.get(node)
    parent = g.world(p) if p is not None else np.eye(4)
    d = parent @ g.sample(node, anim, s) @ np.linalg.inv(g.world(node))
    return FLIP @ d @ FLIP


def origin(g: Gltf, node: int) -> np.ndarray:
    return to_xp(g.world(node)[:3, 3])


def rotvec(r: np.ndarray) -> np.ndarray:
    u, _, vt = np.linalg.svd(r)
    r = u @ vt
    angle = np.arccos(np.clip((np.trace(r) - 1) / 2, -1, 1))
    if angle < 1e-7:
        return np.zeros(3)
    if np.pi - angle < 1e-3:
        w, v = np.linalg.eigh((r + np.eye(3)) / 2)
        return v[:, -1] * angle
    axis = np.array([r[2, 1] - r[1, 2], r[0, 2] - r[2, 0], r[1, 0] - r[0, 1]]) / (2 * np.sin(angle))
    return axis * angle


class Motion:
    """Sampled rigid motion of one node for one clip."""

    def __init__(self, g: Gltf, node: int, anim: str):
        channels = g.node_anims[node][anim]
        times = np.unique(np.concatenate([t for t, _ in channels.values()]))
        length = g.anim_length[anim] or 1.0
        s = np.unique(np.clip(times / length, 0, 1))
        if len(s) > 41:
            s = np.linspace(0, 1, 41)
        if len(s) < 9:
            s = np.unique(np.concatenate([s, np.linspace(0, 1, 9)]))
        self._build(s, [delta(g, node, anim, v) for v in s], origin(g, node))

    @classmethod
    def from_matrices(cls, s: np.ndarray, mats: list, pivot: np.ndarray) -> 'Motion':
        m = cls.__new__(cls)
        m._build(s, mats, pivot)
        return m

    def _build(self, s: np.ndarray, mats: list, pivot: np.ndarray):
        self.s = s
        self.pivot = pivot
        rots, self.hidden = [], []
        for m in mats:
            r = m[:3, :3]
            scale = np.linalg.norm(r, axis=0)
            self.hidden.append(bool(scale.max() < 0.02))
            rots.append(r / np.where(scale > 1e-6, scale, 1))
        self.rots = rots
        self.offset = np.array([m[:3, :3] @ self.pivot + m[:3, 3] - self.pivot for m in mats])
        # continuous rotation vectors (wheels and fans turn more than 180 degrees)
        acc = [rotvec(rots[0])]
        for a, b in zip(rots, rots[1:]):
            step = rotvec(b @ a.T)
            acc.append(acc[-1] + step)
        self.vec = np.array(acc)
        # a sampled half turn has no sign of its own: pin the sample nearest rest to its true value
        rest = int(np.argmin([np.linalg.norm(rotvec(r)) for r in rots]))
        self.vec += rotvec(rots[rest]) - self.vec[rest]
        _, sv, vt = np.linalg.svd(self.vec - 0 * self.vec.mean(0), full_matrices=False)
        self.axis = vt[0] if sv[0] > 1e-6 else np.array([1.0, 0, 0])
        dominant = self.axis[np.argmax(np.abs(self.axis))]
        if dominant < 0:
            self.axis = -self.axis
        self.angle = np.degrees(self.vec @ self.axis)
        residual = np.linalg.norm(self.vec - np.outer(self.vec @ self.axis, self.axis), axis=1).max()
        self.single_axis = residual < np.radians(2.0)

    @property
    def moves(self) -> bool:
        return (np.ptp(self.offset, axis=0).max() > 2e-4 or np.abs(self.offset).max() > 2e-4
                or np.abs(np.degrees(self.vec)).max() > 0.15 or any(self.hidden))

    def apply(self, s: float, points: np.ndarray) -> np.ndarray:
        i = int(np.argmin(np.abs(self.s - s)))
        return (points - self.pivot) @ self.rots[i].T + self.pivot + self.offset[i]


def reduce_keys(values: np.ndarray, data: np.ndarray, tol: float) -> list[int]:
    """Indices of the keys that are not reproduced by linear interpolation of their neighbours."""
    keep = [0, len(values) - 1]

    def split(a, b):
        if b - a < 2:
            return
        x = values[a:b + 1]
        span = x[-1] - x[0]
        f = (x - x[0]) / span if span else np.linspace(0, 1, len(x))
        line = data[a] + np.multiply.outer(f, data[b] - data[a]) if data.ndim > 1 else data[a] + f * (data[b] - data[a])
        err = np.abs(data[a:b + 1] - line)
        if err.ndim > 1:
            err = err.max(1)
        i = int(err.argmax())
        if err[i] > tol and 0 < i < b - a:
            keep.append(a + i)
            split(a, a + i)
            split(a + i, b)

    split(0, len(values) - 1)
    return sorted(set(keep))


def fmt(v: float) -> str:
    return f'{v:.4f}'.rstrip('0').rstrip('.') or '0'


def vec(v) -> str:
    return ' '.join(fmt(float(x)) for x in v)


def lines(motion: Motion, values: np.ndarray, dataref: str) -> list[str]:
    """OBJ8 commands for `motion`, keyed by `values` (the dataref value at each motion.s)."""
    order = np.argsort(values, kind='stable')
    values = values[order]
    offset, angle = motion.offset[order], motion.angle[order]
    unique = np.concatenate([[True], np.diff(values) > 1e-6])
    values, offset, angle = values[unique], offset[unique], angle[unique]
    vectors = motion.vec[order][unique]
    out: list[str] = []
    pivot = motion.pivot
    rotating = np.abs(np.degrees(motion.vec)).max() > 0.15
    translating = np.abs(motion.offset).max() > 2e-4
    positions = pivot + offset
    if translating:
        out.append(f'ANIM_trans_begin\t{dataref}')
        for i in reduce_keys(values, positions, 0.0004):
            out.append(f'ANIM_trans_key\t{fmt(values[i])}\t{vec(positions[i])}')
        out.append('ANIM_trans_end')
    elif rotating:
        out.append(f'ANIM_trans\t{vec(pivot)}\t{vec(pivot)}\t0 0 {dataref}')
    if rotating:
        def block(axis, data):
            out.append(f'ANIM_rotate_begin\t{vec(axis)}\t{dataref}')
            for i in reduce_keys(values, data, 0.2):
                out.append(f'ANIM_rotate_key\t{fmt(values[i])}\t{fmt(data[i])}')
            out.append('ANIM_rotate_end')

        if motion.single_axis:
            block(motion.axis, angle)
        else:
            # Z-Y-X Euler decomposition: R = Rz Ry Rx
            rz, ry, rx = [], [], []
            for v in vectors:
                a = np.linalg.norm(v)
                if a < 1e-9:
                    r = np.eye(3)
                else:
                    k = v / a
                    K = np.array([[0, -k[2], k[1]], [k[2], 0, -k[0]], [-k[1], k[0], 0]])
                    r = np.eye(3) + np.sin(a) * K + (1 - np.cos(a)) * (K @ K)
                ry.append(np.degrees(-np.arcsin(np.clip(r[2, 0], -1, 1))))
                rx.append(np.degrees(np.arctan2(r[2, 1], r[2, 2])))
                rz.append(np.degrees(np.arctan2(r[1, 0], r[0, 0])))
            block((0, 0, 1), np.array(rz))
            block((0, 1, 0), np.array(ry))
            block((1, 0, 0), np.array(rx))
    if translating or rotating:
        back = -pivot
        out.append(f'ANIM_trans\t{vec(back)}\t{vec(back)}\t0 0 {dataref}')
    hidden = [h for h, u in zip(np.array(motion.hidden)[order], unique) if u]
    if any(hidden):
        for i, h in enumerate(hidden):
            if h:
                lo = values[i - 1] if i else values[i] - 1
                hi = values[i + 1] if i + 1 < len(values) else values[i] + 1
                out.append(f'ANIM_hide\t{fmt((lo + values[i]) / 2)}\t{fmt((hi + values[i]) / 2)}\t{dataref}')
    return out
