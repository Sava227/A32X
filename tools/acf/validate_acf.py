#!/usr/bin/env python3
"""Offline checks of the generated a320neo.acf. Exit status 1 on any failure."""
import argparse
import math
import sys
from pathlib import Path

sys.dont_write_bytecode = True
import build_acf as B  # noqa: E402


def validate(out, xplane=B.DEFAULT_XP):
    failures, warnings = [], []

    def check(ok, text):
        print(("  ok    " if ok else "  FAIL  ") + text)
        if not ok:
            failures.append(text)

    path = out / f"{B.NAME}.acf"
    lines = path.read_text(encoding="latin-1").splitlines()
    check(lines[:3] == ["I", "1200 Version", "ACF"], "ACF 1200 header")
    keys = [line.split(" ")[1] for line in lines if line.startswith("P ")]
    check(len(keys) == len(set(keys)), f"{len(keys)} properties, none duplicated")
    _, p = B.read_props(path)

    def n(key):
        return float(p[key])

    def slots(kind):
        return {int(k.split("/")[1]) for k in p if k.startswith(f"_{kind}/") and k.split("/")[1].isdigit()}

    print("parts")
    used_wings = {s for surface in B.SURFACES for s in surface[0]}
    check(slots("wing") == used_wings, f"wing slots {sorted(slots('wing'))}, no scaffold wings left")
    check(slots("body") == {0, 21, 22}, "bodies: fuselage and two nacelles only")
    check(slots("engn") == {0, 1} and slots("prop") == {0, 1} and n("acf/_num_engn") == 2, "two engines only")
    check(all(abs(n(f"_engn/{i}/_thrust_max_limit") - B.THRUST_LBF) < 1 for i in (0, 1)), "LEAP-1A26 thrust")
    check(abs(n("_engn/0/_part_x") + n("_engn/1/_part_x")) < 0.01, "engines symmetric")
    active = [i for i in range(10) if int(p.get(f"_gear/{i}/_gear_type", "0"))]
    check(active == [0, 1, 2], f"gear slots in use: {active}")
    def is_number(text):
        try:
            float(text)
            return True
        except ValueError:
            return False

    leftovers = [k for k, v in p.items() if "_afl_file" not in k and not is_number(v)
                 and any(t in v for t in ("A380", "747", "Boeing", "A388", "a380"))]
    check(not leftovers, f"no scaffold aircraft names {leftovers[:3]}")

    # extent of every section point that is in use
    points = []
    for k, v in p.items():
        if "/_geo_xyz/" not in k or k.endswith("count") or not k.startswith(("_wing/", "_body/")):
            continue
        part = k.split("/_geo_xyz/")[0]
        i, j, axis = map(int, k.rsplit("/", 1)[1].split(","))
        limit_i = 20 if part.startswith("_wing") else int(p[part + "/_s_dim"])
        limit_j = 14 if part.startswith("_wing") else 18
        if i < limit_i and j < limit_j:
            origin = 0.0 if part.startswith("_wing") else n(f"{part}/_part_{'xyz'[axis]}")
            points.append((axis, origin + float(v)))
    lo = [min(v for a, v in points if a == i) for i in range(3)]
    hi = [max(v for a, v in points if a == i) for i in range(3)]
    print(f"  geometry x {lo[0]:.1f}..{hi[0]:.1f}  y {lo[1]:.1f}..{hi[1]:.1f}  z {lo[2]:.1f}..{hi[2]:.1f} ft")
    check(hi[0] < 60 and lo[0] > -60 and lo[2] > -46 and hi[2] < 81 and hi[1] < 33,
          "all part geometry inside the A320neo envelope")

    print("wing")
    span = 2 * hi[0] * 0.3048
    mac, lemac, area = B.mean_chord()
    check(abs(span - 35.8) < 0.5, f"span {span:.2f} m (A320neo 35.80)")
    check(abs(area * 0.092903 - 122.6) < 10, f"area {area * 0.092903:.1f} m2 (reference 122.6)")
    check(abs(mac * 0.3048 - 4.19) < 0.3, f"MAC {mac * 0.3048:.2f} m (reference 4.19)")
    pairs = [(0, 2), (2, 4), (4, 6), (6, 12)]
    joined = True
    for a, b in pairs:
        length, sweep, dihedral = (n(f"_wing/{a + 1}/_{k}") for k in ("semilen_SEG", "sweep_design", "dihed_design"))
        sw, di = math.radians(sweep), math.radians(dihedral)
        step = (length * math.cos(sw) * math.cos(di), length * math.cos(sw) * math.sin(di), length * math.sin(sw))
        for axis, d in zip("xyz", step):
            joined &= abs(n(f"_wing/{a + 1}/_part_{axis}") + d - n(f"_wing/{b + 1}/_part_{axis}")) < 0.05
    check(joined, "wing segments join end to end")

    print("balance")
    cg, fwd, aft = n("acf/_cgZ"), n("acf/_cgZ_fwd"), n("acf/_cgZ_aft")
    percent = [(z - lemac) / mac * 100 for z in (fwd, cg, aft)]
    check(fwd < cg < aft, f"CG {cg:.2f} ft inside limits {fwd:.2f}..{aft:.2f}")
    check(all(10 < v < 45 for v in percent),
          "CG on this wing: fwd %.0f %%, default %.0f %%, aft %.0f %% MAC" % tuple(percent))

    print("gear and eye")
    contact = [n(f"_gear/{i}/_gear_y") - n(f"_gear/{i}/_leg_len") - n(f"_gear/{i}/_tire_radius") for i in range(3)]
    z = [n(f"_gear/{i}/_gear_z") for i in range(3)]
    check(abs(contact[1] - contact[2]) < 0.01 and abs(n("_gear/1/_gear_x") + n("_gear/2/_gear_x")) < 0.01,
          "main gear symmetric")
    check(all(abs(contact[i] - B.GEAR[i]["contact"]) < 0.01 for i in range(3)),
          "uncompressed contacts match the model wheels: nose %.2f, mains %.2f ft" % (contact[0], contact[1]))
    for label, at in (("forward", fwd), ("aft", aft)):
        share = (z[1] - at) / (z[1] - z[0]) * 100
        check(3 < share < 20, f"nose gear carries {share:.1f} % at the {label} CG limit (no tail tip)")
    for weight in (B.M_EMPTY, B.TYPICAL_WEIGHT, B.M_MAX):
        height, pitch = B.static_attitude(weight, cg)
        check(abs(pitch) < 1.0 and 7.8 < height < 9.8,
              f"static at {weight:.0f} lb: CG {height:.2f} ft above ground, pitch {pitch:+.2f} deg (FBW 8.89)")
    height = n("acf/_h_eqlbm")
    eye = n("acf/_pe_xyz/1") - n("acf/_cgY") + height
    check(14 < eye < 18, f"pilot eye {eye:.1f} ft ({eye * 0.3048:.2f} m) above ground")
    nacelle = height + n("acf/_cgY") * -1 + n("_body/21/_part_y") - n("_body/21/_part_rad")
    check(nacelle > 1.0, f"nacelle ground clearance {nacelle:.1f} ft")

    print("fuel and weight")
    rat = [n(f"acf/_tank_rat/{i}") for i in range(9)]
    check(abs(sum(rat) - 1) < 1e-6 and not any(rat[5:]), "five tanks, ratios add to 1")
    fuel = n("acf/_m_fuel_max_tot")
    check(n("acf/_m_empty") < n("acf/_m_max") and fuel * 0.4536 < 19500, f"fuel capacity {fuel * 0.4536:.0f} kg")

    print("files")
    for foil in sorted({v for k, v in p.items() if "_afl_file" in k}):
        check((out / "airfoils" / foil).is_file(), f"airfoil {foil}")
    for name in ("_cockpit.obj", "_vrconfig.txt", "_icon11.png"):
        check((out / f"{B.NAME}{name}").is_file(), B.NAME + name)
    count = int(p["_obja/count"])
    missing = [p[f"_obja/{i}/_v10_att_file_stl"] for i in range(count)
               if not (out / "objects" / p[f"_obja/{i}/_v10_att_file_stl"]).is_file()]
    check(not missing, f"{count} attached objects exist {missing[:4]}")
    if count:
        flags = [int(p[f"_obja/{i}/_obj_flags"]) for i in range(count)]
        check(sum(f == 2061 for f in flags) == 1, "exactly one cockpit (manipulator) object")
        wanted = B.read_manifest(out)
        check([p[f"_obja/{i}/_v10_att_file_stl"] for i in range(count)] == [f for f, _ in wanted],
              "attachments match objects/manifest.json")
    elif (out / "objects/manifest.json").exists():
        check(False, "manifest.json exists but nothing is attached: re-run build_acf.py")
    else:
        warnings.append("no objects/manifest.json yet, so no objects attached")

    for text in warnings:
        print("  warn  " + text)
    print(f"{len(failures)} failure(s), {len(warnings)} warning(s)")
    return 1 if failures else 0


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--xplane", type=Path, default=B.DEFAULT_XP)
    parser.add_argument("--out", type=Path)
    args = parser.parse_args()
    sys.exit(validate(args.out or args.xplane / B.FOLDER, args.xplane))
