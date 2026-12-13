"""Reader for MSFS-flavoured glTF: ASOBO primitive ranges, half-float UVs, node animations."""
from __future__ import annotations

import json
from pathlib import Path

import numpy as np

CTYPE = {5120: np.int8, 5121: np.uint8, 5122: np.int16, 5123: np.uint16, 5125: np.uint32, 5126: np.float32}
NCOMP = {'SCALAR': 1, 'VEC2': 2, 'VEC3': 3, 'VEC4': 4, 'MAT4': 16}


def quat_matrix(q) -> np.ndarray:
    x, y, z, w = q / (np.linalg.norm(q) or 1.0)
    return np.array([[1 - 2 * (y * y + z * z), 2 * (x * y - z * w), 2 * (x * z + y * w)],
                     [2 * (x * y + z * w), 1 - 2 * (x * x + z * z), 2 * (y * z - x * w)],
                     [2 * (x * z - y * w), 2 * (y * z + x * w), 1 - 2 * (x * x + y * y)]])


def trs(t, r, s) -> np.ndarray:
    m = np.eye(4)
    m[:3, :3] = quat_matrix(np.asarray(r, float)) * np.asarray(s, float)
    m[:3, 3] = t
    return m


class Gltf:
    def __init__(self, path: Path):
        self.path = path
        self.doc = json.loads(path.read_text(encoding='utf-8-sig'))
        self.bin = np.fromfile(path.parent / self.doc['buffers'][0]['uri'].replace('\\', '/'), np.uint8)
        self.nodes = self.doc['nodes']
        self.meshes = self.doc.get('meshes', [])
        self.materials = self.doc.get('materials', [])
        self.parent = {c: i for i, n in enumerate(self.nodes) for c in n.get('children', [])}
        self._world: dict[int, np.ndarray] = {}
        self._acc: dict[int, np.ndarray] = {}
        self.node_anims: dict[int, dict[str, dict]] = {}
        self.anim_length: dict[str, float] = {}
        for anim in self.doc.get('animations', []):
            name = anim.get('name', '')
            for ch in anim['channels']:
                node = ch['target'].get('node')
                if node is None:
                    continue
                sampler = anim['samplers'][ch['sampler']]
                times = self.accessor(sampler['input']).reshape(-1).astype(float)
                values = self.accessor(sampler['output']).astype(float)
                raw = self.doc['accessors'][sampler['output']]
                if raw['componentType'] != 5126:
                    values = values / {5120: 127.0, 5121: 255.0, 5122: 32767.0, 5123: 65535.0}[raw['componentType']]
                if sampler.get('interpolation') == 'CUBICSPLINE':
                    values = values[1::3]
                self.node_anims.setdefault(node, {}).setdefault(name, {})[ch['target']['path']] = (times, values)
                self.anim_length[name] = max(self.anim_length.get(name, 0.0), float(times[-1]))

    # ---- accessors
    def accessor(self, index: int) -> np.ndarray:
        if index in self._acc:
            return self._acc[index]
        a = self.doc['accessors'][index]
        view = self.doc['bufferViews'][a['bufferView']]
        ctype = CTYPE[a['componentType']]
        n = NCOMP[a['type']]
        size = ctype().itemsize * n
        stride = view.get('byteStride') or size
        start = view.get('byteOffset', 0) + a.get('byteOffset', 0)
        count = a['count']
        raw = self.bin[start:start + stride * (count - 1) + size]
        if stride != size:
            padded = np.zeros(stride * count, np.uint8)
            padded[:len(raw)] = raw
            raw = padded.reshape(count, stride)[:, :size].reshape(-1)
        out = np.frombuffer(raw.tobytes(), ctype).reshape(count, n)
        self._acc[index] = out
        return out

    def primitive(self, prim: dict):
        """(vertex ids used, triangles re-indexed to those ids) honouring ASOBO ranges."""
        indices = self.accessor(prim['indices']).reshape(-1).astype(np.int64)
        extra = prim.get('extras', {}).get('ASOBO_primitive')
        if extra:
            start = extra.get('StartIndex', 0)
            indices = indices[start:start + 3 * extra['PrimitiveCount']] + extra.get('BaseVertexIndex', 0)
        used, inverse = np.unique(indices, return_inverse=True)
        return used, inverse.reshape(-1, 3)

    def attributes(self, prim: dict, used: np.ndarray):
        at = prim['attributes']
        pos = self.accessor(at['POSITION'])[used].astype(float)
        if 'NORMAL' in at:
            raw = self.accessor(at['NORMAL'])[used]
            nrm = raw[:, :3].astype(float)
            if raw.dtype == np.int8:
                nrm /= 127.0
        else:
            nrm = np.tile([0.0, 1.0, 0.0], (len(used), 1))
        uv = np.zeros((len(used), 2))
        if 'TEXCOORD_0' in at:
            raw = self.accessor(at['TEXCOORD_0'])[used]
            if raw.dtype == np.int16:
                uv = np.ascontiguousarray(raw).view(np.float16).astype(float)
            else:
                uv = raw.astype(float)
        joints = weights = None
        if 'JOINTS_0' in at and 'WEIGHTS_0' in at:
            joints = self.accessor(at['JOINTS_0'])[used].astype(int)
            w = self.accessor(at['WEIGHTS_0'])[used]
            if w.shape[1] == 1:
                weights = np.zeros((len(used), 4))
                weights[:, 0] = 1.0
            else:
                weights = w.astype(float)
                if w.dtype != np.float32:
                    weights /= np.iinfo(w.dtype).max
        return pos, nrm, uv, joints, weights

    # ---- nodes
    def rest_trs(self, i: int):
        n = self.nodes[i]
        return (np.array(n.get('translation', [0, 0, 0]), float), np.array(n.get('rotation', [0, 0, 0, 1]), float),
                np.array(n.get('scale', [1, 1, 1]), float))

    def local(self, i: int) -> np.ndarray:
        n = self.nodes[i]
        if 'matrix' in n:
            return np.array(n['matrix'], float).reshape(4, 4).T
        return trs(*self.rest_trs(i))

    def world(self, i: int) -> np.ndarray:
        if i not in self._world:
            p = self.parent.get(i)
            self._world[i] = (self.world(p) if p is not None else np.eye(4)) @ self.local(i)
        return self._world[i]

    def chain(self, i: int) -> list[int]:
        out = [i]
        while out[-1] in self.parent:
            out.append(self.parent[out[-1]])
        return out[::-1]

    def sample(self, node: int, anim: str, s: float) -> np.ndarray:
        """Local matrix of a node at position s (0..1) of the named clip."""
        t, r, sc = self.rest_trs(node)
        time = s * self.anim_length[anim]
        for path, (times, values) in self.node_anims[node][anim].items():
            i = int(np.clip(np.searchsorted(times, time, 'right') - 1, 0, len(times) - 1))
            j = min(i + 1, len(times) - 1)
            f = 0.0 if times[j] <= times[i] else float(np.clip((time - times[i]) / (times[j] - times[i]), 0, 1))
            a, b = values[i], values[j]
            if path == 'rotation':
                if np.dot(a, b) < 0:
                    b = -b
                r = a * (1 - f) + b * f
            elif path == 'translation':
                t = a * (1 - f) + b * f
            elif path == 'scale':
                sc = a * (1 - f) + b * f
        return trs(t, r, sc)

    def rest_vertices(self, node: int, pos, nrm, joints, weights):
        """Rest-pose model-space positions/normals and the node each vertex follows.

        MSFS skins are stored in model space: joint * inverseBind is either identity or the
        mesh node's own world matrix, so the bind pose is the raw vertex data.
        """
        n = self.nodes[node]
        if 'skin' in n and joints is not None:
            jn = np.array(self.doc['skins'][n['skin']]['joints'])
            joints = np.clip(joints, 0, len(jn) - 1)
            p, q = pos.copy(), nrm.copy()
            anchor = jn[joints[np.arange(len(pos)), weights.argmax(1)]]
        else:
            m = self.world(node)
            p = pos @ m[:3, :3].T + m[:3, 3]
            q = nrm @ np.linalg.inv(m[:3, :3])
            anchor = np.full(len(pos), node)
        length = np.linalg.norm(q, axis=1, keepdims=True)
        length[length == 0] = 1
        return p, q / length, anchor
