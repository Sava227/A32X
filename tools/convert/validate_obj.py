#!/usr/bin/env python3
"""Structural checks on the converted OBJ8 files, without X-Plane.

Usage: validate_obj.py <aircraft folder>
Checks counts, index and TRIS ranges, animation nesting, textures, and that every
a32x dataref, command and cockpit device an object names exists.
"""
import collections
import json
import sys
from pathlib import Path


def check(path: Path, anims: set, lamps: set, commands: set, devices: set) -> list:
    errors = []
    declared = None
    vertices = indices = depth = 0
    max_index = -1
    ranges = []
    keyframes = None

    def known(ref: str):
        for prefix, ids in (('a32x/anim/', anims), ('a32x/lamp/', lamps), ('a32x/cockpit/', commands)):
            if ref.startswith(prefix) and ref[len(prefix):] not in ids:
                errors.append(f'unknown {ref}')

    for number, line in enumerate(path.read_text().splitlines(), 1):
        words = line.split()
        if not words:
            continue
        key = words[0]
        for word in words[1:]:
            known(word)
        if key == 'POINT_COUNTS':
            declared = (int(words[1]), int(words[4]))
        elif key == 'VT':
            vertices += 1
            if len(words) != 9:
                errors.append(f'line {number}: VT needs 8 numbers')
        elif key in ('IDX10', 'IDX'):
            values = [int(w) for w in words[1:]]
            indices += len(values)
            max_index = max([max_index] + values)
        elif key == 'TRIS':
            ranges.append((int(words[1]), int(words[2])))
        elif key == 'ANIM_begin':
            depth += 1
        elif key == 'ANIM_end':
            depth -= 1
            if depth < 0:
                errors.append(f'line {number}: ANIM_end without begin')
                depth = 0
        elif key in ('ANIM_trans_begin', 'ANIM_rotate_begin'):
            keyframes = []
        elif key in ('ANIM_trans_key', 'ANIM_rotate_key'):
            keyframes.append(float(words[1]))
        elif key in ('ANIM_trans_end', 'ANIM_rotate_end'):
            if len(keyframes) < 2 or keyframes != sorted(keyframes):
                errors.append(f'line {number}: keys missing or not increasing {keyframes[:6]}')
            keyframes = None
        elif key == 'ATTR_cockpit_device' and words[1] not in devices:
            errors.append(f'unknown device {words[1]}')
        elif key.startswith('TEXTURE') and len(words) > 1:
            name = words[-1]
            if not (path.parent / name).exists() and not (path.parent / name).with_suffix('.dds').exists():
                errors.append(f'missing texture {name}')
    if declared != (vertices, indices):
        errors.append(f'POINT_COUNTS {declared} but {vertices} vertices, {indices} indices')
    if max_index >= vertices:
        errors.append(f'index {max_index} beyond {vertices} vertices')
    for start, count in ranges:
        if start + count > indices or count % 3:
            errors.append(f'bad TRIS {start} {count}')
    if depth:
        errors.append(f'{depth} ANIM_begin not closed')
    return errors


def main():
    aircraft = Path(sys.argv[1])
    cockpit = json.loads((aircraft / 'plugins/A32XSystems/cockpit.json').read_text())
    ids = {key: {str(entry['id']) for entry in cockpit[key]} for key in ('anims', 'lamps', 'commands')}
    display_file = aircraft / 'plugins/A32XDisplays/displays.json'
    if not display_file.exists():
        display_file = Path(__file__).resolve().parents[2] / 'config/displays.json'
    devices = {entry['id'] for entry in json.loads(display_file.read_text())['devices']}

    failed = collections.Counter()
    objects = sorted((aircraft / 'objects').glob('*.obj'))
    for path in objects:
        for error in sorted(set(check(path, ids['anims'], ids['lamps'], ids['commands'], devices))):
            print(f'{path.name}: {error}')
            failed[path.name] += 1
    print(f'{len(objects)} objects checked, {len(failed)} with errors')
    sys.exit(1 if failed else 0)


if __name__ == '__main__':
    main()
