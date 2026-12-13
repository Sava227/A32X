"""MSFS DDS (DXT/BC5/BC7) -> X-Plane DDS: albedo, NORMAL_METALNESS and _LIT maps."""
from __future__ import annotations

import io
import struct
import subprocess
import tempfile
from pathlib import Path

import numpy as np
from PIL import Image

Image.MAX_IMAGE_PIXELS = None


def read_dds(path: Path, size: int) -> Image.Image:
    """Decode the mip level closest to (not above) `size` instead of the full 8k surface."""
    data = path.read_bytes()
    height, width = struct.unpack_from('<II', data, 12)
    mips = max(1, struct.unpack_from('<I', data, 28)[0])
    fourcc = data[84:88]
    header = 148 if fourcc == b'DX10' else 128
    block = 8 if fourcc in (b'DXT1', b'ATI1', b'BC4S', b'BC4U') else 16
    offset, w, h, level = header, width, height, 0
    while max(w, h) > size and level + 1 < mips:
        offset += max(1, (w + 3) // 4) * max(1, (h + 3) // 4) * block
        w, h, level = max(1, w // 2), max(1, h // 2), level + 1
    length = max(1, (w + 3) // 4) * max(1, (h + 3) // 4) * block
    patched = bytearray(data[:header])
    struct.pack_into('<II', patched, 12, h, w)
    struct.pack_into('<I', patched, 20, length)
    struct.pack_into('<I', patched, 28, 1)
    img = Image.open(io.BytesIO(bytes(patched) + data[offset:offset + length]))
    img.load()
    return img


def pow2(n: int) -> int:
    return 1 << max(2, int(round(np.log2(max(n, 4)))))


class Textures:
    def __init__(self, package: Path, out: Path, tool: Path):
        planes = package / 'SimObjects/AirPlanes'
        self.index: dict[str, Path] = {}
        # later folders do not override earlier ones: livery first, then the base airframe
        for folder in (planes / '_FlyByWire_A320_NEO-LIVERY/TEXTURE.FBW', planes / 'FlyByWire_A320_NEO/TEXTURE'):
            for f in folder.glob('*'):
                if f.suffix.lower() == '.dds':
                    self.index.setdefault(f.name.lower(), f)
        self.out = out
        self.tool = tool
        out.mkdir(parents=True, exist_ok=True)
        self.done: dict[tuple, str] = {}
        self.names: set[str] = set()
        self.missing: set[str] = set()

    def find(self, uri: str | None) -> Path | None:
        if not uri:
            return None
        name = uri.replace('\\', '/').split('/')[-1].lower()
        for candidate in (name, name + '.dds'):
            if candidate in self.index:
                return self.index[candidate]
        self.missing.add(name)
        return None

    def load(self, path: Path, size: int, mode: str = 'RGBA') -> np.ndarray:
        img = read_dds(path, size)
        img = img.convert(mode)
        w, h = pow2(img.width), pow2(img.height)
        while max(w, h) > size:
            w, h = max(4, w // 2), max(4, h // 2)
        if (w, h) != img.size:
            img = img.resize((w, h), Image.BOX)
        return np.asarray(img)

    def stem(self, path: Path | None, fallback: str) -> str:
        base = path.name.lower().split('.')[0] if path else fallback.lower()
        base = ''.join(c if c.isalnum() else '_' for c in base)
        for tail in ('_albd', '_albedo', '_alb', '_norm', '_normal'):
            if base.endswith(tail):
                base = base[:-len(tail)]
        return base

    def unique(self, name: str) -> str:
        candidate, i = name, 2
        while candidate in self.names:
            candidate, i = f'{name}{i}', i + 1
        self.names.add(candidate)
        return candidate

    def write(self, name: str, rgba: np.ndarray, alpha_test: float | None = None) -> str:
        target = self.out / f'{name}.dds'
        with tempfile.TemporaryDirectory() as tmp:
            png = Path(tmp) / 'in.png'
            Image.fromarray(rgba, 'RGBA').save(png, compress_level=1)
            command = [str(self.tool)]
            if alpha_test is not None:
                command += ['--alpha-test', str(alpha_test)]
            subprocess.run(command + [str(png), str(target)], check=True, stdout=subprocess.DEVNULL)
        return f'tex/{name}.dds'

    # ---- the three maps of a material
    def albedo(self, uri, factor, comp_uri, size: int, keep_alpha: bool, tag: str) -> str | None:
        path, comp = self.find(uri), self.find(comp_uri)
        factor = tuple(round(float(x), 3) for x in (factor or (1, 1, 1, 1)))
        key = ('alb', str(path), factor, str(comp), size, keep_alpha)
        if key in self.done:
            return self.done[key]
        if path is None:
            colour = np.clip(np.array(factor) * 255, 0, 255).astype(np.uint8)
            if not factor[:3] == (1, 1, 1):
                colour[:3] = np.clip(np.power(np.array(factor[:3]), 1 / 2.2) * 255, 0, 255).astype(np.uint8)
            if not keep_alpha:
                colour[3] = 255
            rgba = np.tile(colour, (8, 8, 1))
            name = self.unique(f'flat_{tag}')
        else:
            rgba = self.load(path, size).copy()
            if factor != (1, 1, 1, 1):
                rgba = np.clip(rgba * np.array(factor), 0, 255).astype(np.uint8)
            if not keep_alpha:
                rgba[..., 3] = 255
            if comp is not None:
                ao = np.asarray(Image.fromarray(self.load(comp, size)[..., 0]).resize(
                    (rgba.shape[1], rgba.shape[0]), Image.BILINEAR), np.float32) / 255.0
                rgba[..., :3] = (rgba[..., :3] * (0.5 + 0.5 * ao)[..., None]).astype(np.uint8)
            name = self.unique(self.stem(path, tag))
        self.done[key] = self.write(name, rgba)
        return self.done[key]

    def normal(self, normal_uri, comp_uri, size: int, factors=(1.0, 1.0)) -> str | None:
        path, comp = self.find(normal_uri), self.find(comp_uri)
        if path is None and comp is None:
            return None
        metal_f, rough_f = factors
        key = ('nml', str(path), str(comp), size, metal_f, rough_f)
        if key in self.done:
            return self.done[key]
        a = self.load(path, size, 'RGB') if path else None
        c = self.load(comp, size, 'RGB') if comp else None
        shape = (a if a is not None else c).shape[:2]
        out = np.zeros(shape + (4,), np.uint8)
        if a is not None:
            out[..., 0] = a[..., 0]
            out[..., 1] = 255 - a[..., 1]          # DirectX green -> OpenGL
        else:
            out[..., 0:2] = 128
        if c is not None:
            if c.shape[:2] != shape:
                c = np.asarray(Image.fromarray(c).resize((shape[1], shape[0]), Image.BILINEAR))
            out[..., 2] = np.clip(c[..., 2] * metal_f, 0, 255)
            out[..., 3] = np.clip(255 - c[..., 1] * rough_f, 0, 255)
        else:
            out[..., 3] = 64
        name = self.unique(self.stem(path or comp, 'n') + '_nml')
        self.done[key] = self.write(name, out)
        return self.done[key]

    def lit(self, uri, factor, size: int) -> str | None:
        path = self.find(uri)
        if path is None:
            return None
        factor = tuple(round(float(x), 3) for x in (factor or (1, 1, 1)))
        key = ('lit', str(path), factor, size)
        if key not in self.done:
            rgba = self.load(path, size).copy()
            # MSFS scales emissive by the engine exposure; normalise so lamps read at night
            gain = np.clip(np.array(factor) * 1.7, 0, 1.0)
            rgba[..., :3] = np.clip(rgba[..., :3] * gain, 0, 255).astype(np.uint8)
            rgba[..., 3] = 255
            self.done[key] = self.write(self.unique(self.stem(path, 'lit') + '_lit'), rgba)
        return self.done[key]
