#!/usr/bin/env python3
# SPDX-License-Identifier: GPL-3.0-or-later
"""Build A32XDisplays (arm64 macOS) and install it into the aircraft.

    build.py [--package <flybywire-aircraft-a320-neo>] [--sdk <XPLM SDK>] [--aircraft <A32X-XP12>]
             [--no-install] [--test]

Build products stay under ~/Library/Caches/A32X-build/displays. --test also builds the offline
harness (test/harness.c), which runs the plugin against a stand-in simulator and provider.
"""
import argparse
import os
import shutil
import subprocess
import sys
from pathlib import Path

HERE = Path(__file__).resolve().parent
ROOT = HERE.parent.parent
XP = Path.home() / "Library/Application Support/Steam/steamapps/common/X-Plane 12"


def run(*command):
    subprocess.run([str(c) for c in command], check=True)


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--package", default=str(Path.home() / "Downloads/flybywire-aircraft-a320-neo"))
    ap.add_argument("--sdk", default=os.environ.get("XPLM_SDK") or str(XP / "Aircraft/A220 FMS Dev/source/A220_FMS/SDK"))
    ap.add_argument("--aircraft", default=str(XP / "Aircraft/A32X-XP12"))
    ap.add_argument("--out", default=str(Path.home() / "Library/Caches/A32X-build/displays"))
    ap.add_argument("--no-install", action="store_true")
    ap.add_argument("--test", action="store_true")
    args = ap.parse_args()
    sdk, out, package = Path(args.sdk), Path(args.out), Path(args.package)
    headers = sdk / "CHeaders/XPLM"
    if not (headers / "XPLMDisplay.h").is_file():
        sys.exit(f"no X-Plane SDK at {sdk} (give --sdk or XPLM_SDK; 4.1 or later)")
    if shutil.disk_usage(Path.home()).free < 1.6e9:
        sys.exit("less than 1.6 GB free; not building")
    out.mkdir(parents=True, exist_ok=True)

    clang = ["xcrun", "clang", "-arch", "arm64", "-mmacosx-version-min=13.0", "-O2", "-Wall", "-Wextra",
             "-Wno-unused-parameter", "-Wno-deprecated-declarations"]
    xplm = ["-DAPL=1", "-DXPLM200=1", "-DXPLM210=1", "-DXPLM300=1", "-DXPLM301=1", "-DXPLM303=1", "-DXPLM400=1",
            "-DXPLM410=1", "-I", headers, "-I", ROOT / "native/include", "-I", HERE / "src"]
    sources = [HERE / "src/plugin.c", HERE / "src/surface.c"]
    frameworks = ["-framework", "OpenGL", "-framework", "IOSurface", "-framework", "CoreFoundation"]
    xpl, host = out / "A32XDisplays.xpl", out / "a32x-display-host"
    run(*clang, "-std=c11", "-fvisibility=hidden", *xplm, "-dynamiclib", *sources,
        "-F", sdk / "Libraries/Mac", "-framework", "XPLM", *frameworks,
        "-Wl,-install_name,A32XDisplays.xpl", "-o", xpl)
    run(*clang, "-fobjc-arc", HERE / "src/host.m", "-o", host, "-framework", "Cocoa", "-framework", "WebKit",
        "-framework", "Accelerate", "-framework", "IOSurface")
    for binary in (xpl, host):
        run("codesign", "--force", "--sign", "-", binary)
    if args.test:
        run(*clang, "-std=c11", *xplm, HERE / "test/harness.c", *sources, *frameworks,
            "-framework", "ImageIO", "-framework", "CoreGraphics", "-o", out / "harness")

    html = out / "html"
    run(sys.executable, "-I", HERE / "import_html.py", package, html)
    shutil.copytree(HERE / "js", html / "a32x", dirs_exist_ok=True, ignore=shutil.ignore_patterns("__pycache__"))

    if args.no_install:
        return
    aircraft = Path(args.aircraft)
    if not aircraft.is_dir():
        sys.exit(f"aircraft folder missing: {aircraft}")
    plugin = aircraft / "plugins/A32XDisplays"
    (plugin / "mac_x64").mkdir(parents=True, exist_ok=True)
    for source, target in ((xpl, "mac_x64/A32XDisplays.xpl"), (host, "mac_x64/a32x-display-host"),
                           (ROOT / "config/displays.json", "displays.json")):
        # a new file, then rename: replacing a signed binary in place breaks its signature cache
        temporary = plugin / (target + ".new")
        shutil.copy2(source, temporary)
        os.replace(temporary, plugin / target)
    shutil.rmtree(plugin / "html", ignore_errors=True)
    run("cp", "-cR", html, plugin / "html")  # an APFS clone: no second copy of the data
    print(f"installed {plugin}")


if __name__ == "__main__":
    main()
