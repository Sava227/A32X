#!/usr/bin/env python3
# SPDX-License-Identifier: GPL-3.0-or-later
"""Copy the parts of an installed FlyByWire A32NX package that the display host renders.

    import_html.py <flybywire-aircraft-a320-neo> <plugin-dir>/html

Only the instrument bundles (no source maps), the fonts their style sheets name, the instrument
images, the two shared scripts and the flyPad's config files are copied, plus our own shim in a32x/.
Nothing copied here belongs in the repository.
"""
import os
import re
import shutil
import sys

INSTRUMENTS = ["PFD", "ND", "EWD", "SD", "FCU", "ISIS", "Clock", "DCDU", "MCDU", "RMP", "ATC", "RTPI", "BAT",
               "EFB", "SystemsHost", "ExtrasHost"]
BASE = "html_ui/Pages/VCockpit/Instruments"


def copy_file(src, dst):
    os.makedirs(os.path.dirname(dst), exist_ok=True)
    if os.path.exists(dst) and os.path.getsize(dst) == os.path.getsize(src) and os.path.getmtime(dst) >= os.path.getmtime(src):
        return 0
    shutil.copyfile(src, dst)
    return os.path.getsize(src)


def copy_tree(src, dst, skip=(".map", ".DS_Store")):
    total = 0
    for root, _, files in os.walk(src):
        for name in files:
            if name.endswith(skip):
                continue
            path = os.path.join(root, name)
            total += copy_file(path, os.path.join(dst, os.path.relpath(path, src)))
    return total


def main():
    if len(sys.argv) != 3:
        sys.exit(__doc__)
    package, out = sys.argv[1], sys.argv[2]
    if not os.path.isdir(os.path.join(package, BASE, "A32NX")):
        sys.exit(f"{package} is not an A32NX package")
    total = 0
    assets = set()
    for name in INSTRUMENTS:
        src = os.path.join(package, BASE, "A32NX", name)
        total += copy_tree(src, os.path.join(out, "Pages/VCockpit/Instruments/A32NX", name))
        for entry in os.listdir(src):
            if entry.endswith((".css", ".js", ".html")):
                with open(os.path.join(src, entry), encoding="utf-8", errors="replace") as f:
                    text = f.read()
                assets.update(re.findall(r"/(Fonts/fbw-a32nx/[A-Za-z0-9_\- ]+\.(?:ttf|otf|woff2?))", text))
    # The flyPad's optional scripts (Arabic, Hebrew, CJK ...) are large; keep Latin only.
    for rel in sorted(assets):
        if "NotoSans" in rel:
            continue
        src = os.path.join(package, "html_ui", rel)
        if os.path.exists(src):
            total += copy_file(src, os.path.join(out, rel))
    total += copy_tree(os.path.join(package, "html_ui/Images/fbw-a32nx"), os.path.join(out, "Images/fbw-a32nx"))
    total += copy_tree(os.path.join(package, "html_ui/JS/fbw-a32nx"), os.path.join(out, "JS/fbw-a32nx"))
    mapcfg = os.path.join(package, BASE, "Airliners/FlyByWire_A320_Neo/EFB/mapConfig.json")
    if os.path.exists(mapcfg):
        total += copy_file(mapcfg, os.path.join(out, "Pages/VCockpit/Instruments/Airliners/FlyByWire_A320_Neo/EFB/mapConfig.json"))
    total += copy_tree(os.path.join(package, "config"), os.path.join(out, "VFS/config"))
    info = os.path.join(package, "a32nx_build_info.json")
    if os.path.exists(info):
        total += copy_file(info, os.path.join(out, "VFS/a32nx_build_info.json"))
    total += copy_tree(os.path.join(os.path.dirname(os.path.abspath(__file__)), "js"), os.path.join(out, "a32x"),
                       skip=(".pyc", ".DS_Store"))
    print(f"imported {total / 1e6:.1f} MB into {out}")


if __name__ == "__main__":
    main()
