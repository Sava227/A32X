#!/usr/bin/env python3
"""Generate the A32X-XP12 flight model: a320neo.acf (A320-251N, LEAP-1A26).

The ACF scaffold is the A380X-XP12 ACF, itself derived from mSparks43/747-400
(CC BY-NC-SA 4.0); the generated .acf stays under that licence.
Data: FlyByWire A32NX flight_model.cfg / engines.cfg / cameras.cfg, the A32NX
exterior model (measured) and public A320neo figures.

Units are X-Plane's ACF units: feet, pounds; +x right, +y up, +z aft, origin =
MSFS datum (see docs/INTERFACE.md). Re-run after the models are converted so
objects/manifest.json is picked up:  python3 tools/acf/build_acf.py
"""
import argparse
import json
import math
import re
import shutil
import sys
from pathlib import Path

DEFAULT_XP = Path.home() / "Library/Application Support/Steam/steamapps/common/X-Plane 12"
SCAFFOLD = "Aircraft/A380X-XP12 Latest/A380X-XP12.acf"
FOLDER = "Aircraft/A32X-XP12"
NAME = "a320neo"

# --- weights, CG, inertia (FBW flight_model.cfg) ---------------------------
M_EMPTY, M_MAX = 93697.0, 174165.0
FUEL_DENSITY = 6.7                       # lb / US gal, Jet A
# tank order: centre, L inner, R inner, L outer, R outer
TANKS = [("Center tank", 2179, (0.0, 1.0, 4.5)),
         ("Left inner tank", 1816, (-13.0, 2.0, 8.0)),
         ("Right inner tank", 1816, (13.0, 2.0, 8.0)),
         ("Left outer tank", 228, (-27.0, 3.0, 16.9)),
         ("Right outer tank", 228, (27.0, 3.0, 16.9))]
MAC_FBW, CG_Z = 13.76, 9.42              # CG_Z = 30 % MAC
LEMAC = CG_Z - 0.30 * MAC_FBW
CG_Z_FWD, CG_Z_AFT = LEMAC + 0.16 * MAC_FBW, LEMAC + 0.40 * MAC_FBW
CG_Y = 0.0
# radius of gyration squared (m^2): pitch, yaw, roll. FBW MOI (slug ft^2
# 2453714 / 3166138 / 989005) spread over ~62 t operating weight.
J_PITCH, J_YAW, J_ROLL = 62.0, 80.0, 26.0

# --- pilot eye (FBW eyepoint + Pilot camera offset) ------------------------
EYE = (-1.87, 6.89, -36.26)

# --- engines ---------------------------------------------------------------
THRUST_LBF = 27120.0                     # LEAP-1A26, FBW engines.cfg
ENGINE_X, ENGINE_Y, ENGINE_Z = 18.95, -2.90, 0.0

# --- landing gear (contact heights = uncompressed wheels of the A32NX model)
# name, x, z, uncompressed contact y, tyre radius, leg, (def, lbf) preload, max
GEAR = [
    dict(x=0.0, z=-27.4, contact=-9.30, radius=1.26, leg=6.5, preload=(0.35, 8000.0), max=(1.10, 35000.0),
         psi=180.0, width=0.5, brakes=0, steer=(75.0, 6.0), lonR=100.0, latR=0.0, lonE=0.0),
    dict(x=-12.45, z=13.6, contact=-9.63, radius=1.92, leg=7.0, preload=(0.50, 30000.0), max=(1.00, 80000.0),
         psi=210.0, width=0.7, brakes=1, steer=(0.0, 0.0), lonR=0.0, latR=83.0, lonE=-4.0),
    dict(x=12.45, z=13.6, contact=-9.63, radius=1.92, leg=7.0, preload=(0.50, 30000.0), max=(1.00, 80000.0),
         psi=210.0, width=0.7, brakes=1, steer=(0.0, 0.0), lonR=0.0, latR=-83.0, lonE=-4.0),
]
TYPICAL_WEIGHT = 141000.0
RAD_ALT_Y = -2.2                          # antenna on the belly, aft of the wing

# --- aerodynamic surfaces: station = (x, y, leading-edge z, chord) ---------
W0 = (0.0, 0.15, -5.16, 23.18)
W1 = (6.5, 0.80, -1.91, 19.90)
W2 = (21.3, 2.25, 5.50, 12.50)
W3 = (45.0, 4.55, 17.34, 7.46)
W4 = (55.8, 5.60, 22.74, 5.40)
TIP = (58.7, 13.60, 31.30, 2.00)         # sharklet top
ROOT_F, MID_F, TIP_F = ("Boeing Root (high subsonic).afl", "Boeing Mid (high subsonic).afl",
                        "Boeing Tip (high subsonic).afl")
SYM_F = "NACA 0009 (symmetrical).afl"
# slots (left, right), root, tip, incidence (root, tip), airfoils, controls {key: (from, to)}
SURFACES = [
    ((0, 1), W0, W1, (3.0, 2.8), (ROOT_F, ROOT_F, ROOT_F), {}),
    ((2, 3), W1, W2, (2.8, 1.8), (ROOT_F, MID_F, MID_F),
     {"flap1": (7.2, 21.3), "slat1": (7.4, 18.0), "sbrk1": (16.3, 21.0)}),
    ((4, 5), W2, W3, (1.8, 0.8), (MID_F, MID_F, TIP_F),
     {"flap1": (21.3, 45.0), "slat1": (21.3, 45.0), "spoi1": (22.6, 44.3)}),
    ((6, 7), W3, W4, (0.8, 0.0), (TIP_F, TIP_F, TIP_F), {"slat1": (45.0, 54.3), "ailn1": (45.4, 54.2)}),
    ((8, 9), (0.0, 7.05, 59.3, 12.9), (20.8, 9.45, 72.0, 4.5), (0.0, 0.0), (SYM_F,) * 3,
     {"elev1": (3.5, 20.8)}),
    ((10,), (0.0, 11.5, 53.0, 15.0), (0.0, 30.9, 69.5, 7.3), (0.0, 0.0), (SYM_F,) * 3, {"rudd1": (-1.0, 1.0)}),
    ((12, 13), W4, TIP, (0.0, 0.0), (TIP_F,) * 3, {}),
]
CONTROLS = ("ailn1", "ailn2", "elev1", "elev2", "flap1", "flap2", "rudd1", "rudd2",
            "sbrk1", "sbrk2", "slat1", "slat2", "spoi1", "spoi2", "yawbr")

# --- bodies: fuselage stations (z, bottom y, top y, half width) ------------
FUSELAGE = [(-44.49, 2.3, 2.3, 0.0), (-43.0, -0.46, 5.29, 2.75), (-41.0, -1.11, 6.49, 3.74),
            (-38.0, -1.9, 8.76, 5.0), (-34.0, -2.1, 10.37, 5.94), (-28.0, -2.2, 11.34, 6.4),
            (-16.0, -2.3, 11.45, 6.5), (0.0, -2.3, 11.45, 6.5), (16.0, -2.3, 11.45, 6.5),
            (30.0, -2.1, 11.5, 6.5), (45.0, -1.2, 11.5, 6.35), (55.0, 0.5, 11.5, 5.6),
            (65.0, 3.3, 11.2, 3.9), (72.0, 5.0, 10.8, 2.4), (77.0, 6.6, 10.0, 1.2), (79.13, 8.4, 8.4, 0.0)]
NACELLE = [(z, -r, r, r) for z, r in ((-8.0, 0.0), (-8.0, 3.55), (-7.0, 3.95), (-5.0, 4.05), (-3.0, 4.1),
                                      (-1.0, 3.95), (1.0, 3.5), (3.0, 2.75), (4.5, 2.2), (6.0, 1.4),
                                      (8.0, 0.8), (10.0, 0.0))]

# (chord fraction, height / chord) around an airfoil section, 14 points
FOIL = [(0, 0), (.03, .030), (.10, .048), (.25, .060), (.45, .055), (.75, .025), (1, 0),
        (1, 0), (.75, -.015), (.45, -.045), (.25, -.050), (.10, -.040), (.03, -.025), (0, 0)]

OBJECT_FLAGS = {"exterior": (24, 0), "exterior_glass": (24, 0), "cabin": (13, 1),
                "cockpit": (13, 1), "cockpit_controls": (2061, 1)}


def fmt(value):
    if isinstance(value, bool):
        return str(int(value))
    if isinstance(value, float):
        return f"{value:.9f}"
    return str(value)


def qc(station):
    x, y, le, chord = station
    return (x, y, le + 0.25 * chord)


def segment(root, tip):
    """semi-length, quarter-chord sweep and dihedral in X-Plane's convention."""
    dx, dy, dz = (b - a for a, b in zip(qc(root), qc(tip)))
    length = math.sqrt(dx * dx + dy * dy + dz * dz)
    return length, math.degrees(math.asin(dz / length)), math.degrees(math.atan2(dy, dx))


def mean_chord(surfaces=SURFACES[:4]):
    """(MAC, leading-edge z of the MAC, area of both halves)."""
    area = chord2 = lez = 0.0
    for _, root, tip, *_rest in surfaces:
        steps = 200
        width = (tip[0] - root[0]) / steps
        for i in range(steps):
            t = (i + 0.5) / steps
            chord = root[3] + t * (tip[3] - root[3])
            area += chord * width
            chord2 += chord * chord * width
            lez += chord * (root[2] + t * (tip[2] - root[2])) * width
    return chord2 / area, lez / area, 2 * area


def deflection(gear, load):
    (d1, f1), (d2, f2) = gear["preload"], gear["max"]
    if load <= f1:
        return d1 * load / f1
    return d1 + (d2 - d1) * (load - f1) / (f2 - f1)


def static_attitude(weight=TYPICAL_WEIGHT, cg_z=CG_Z):
    """(CG height above ground, pitch in degrees) standing on the struts."""
    nose, main = GEAR[0], GEAR[1]
    base = main["z"] - nose["z"]
    nose_load = weight * (main["z"] - cg_z) / base
    main_load = (weight - nose_load) / 2
    nose_y = nose["contact"] + deflection(nose, nose_load)
    main_y = main["contact"] + deflection(main, main_load)
    pitch = math.degrees(math.atan2(nose_y - main_y, base))
    ground_at_cg = nose_y + (main_y - nose_y) * (cg_z - nose["z"]) / base
    return CG_Y - ground_at_cg, pitch


# --- scaffold ----------------------------------------------------------------
def read_props(path):
    lines = path.read_text(encoding="latin-1").splitlines()
    begin, end = lines.index("PROPERTIES_BEGIN"), lines.index("PROPERTIES_END")
    props = {}
    for line in lines[begin + 1:end]:
        if line.startswith("P "):
            _, key, *value = line.split(" ", 2)
            props[key] = value[0] if value else ""
    return lines[:begin + 1], props


class Props:
    def __init__(self, data):
        self.data = data

    def __setitem__(self, key, value):
        self.data[key] = fmt(value)

    def set(self, prefix, **values):
        for key, value in values.items():
            self[f"{prefix}/_{key}"] = value

    def vector(self, key, values):
        for i, value in enumerate(values):
            self[f"{key}/{i}"] = float(value)

    def drop(self, pattern):
        regex = re.compile(pattern)
        for key in [k for k in self.data if regex.match(k)]:
            del self.data[key]

    def zero(self, pattern):
        regex = re.compile(pattern)
        for key in self.data:
            if regex.match(key):
                self.data[key] = "0.000000000" if "." in self.data[key] else "0"


def wing_geometry(p, slot, side, root, tip, dihedral):
    """Plane-Maker style section points (absolute), 10 elements = 20 span stations."""
    a, b = qc(root), qc(tip)
    normal = (-math.sin(math.radians(dihedral)) * side, math.cos(math.radians(dihedral)))
    p.zero(rf"_wing/{slot}/_geo_xyz/\d")
    for i in range(20):
        f = ((i + 1) // 2) / 10
        x, y, z = (a[k] + f * (b[k] - a[k]) for k in range(3))
        x *= side
        chord = root[3] + f * (tip[3] - root[3])
        for j, (xc, h) in enumerate(FOIL):
            point = (x + normal[0] * h * chord, y + normal[1] * h * chord, z + (xc - 0.25) * chord)
            for k in range(3):
                p[f"_wing/{slot}/_geo_xyz/{i},{j},{k}"] = float(point[k])


def build_wings(p, invisible):
    used = {slot for surface in SURFACES for slot in surface[0]}
    p.drop(rf"_wing/(?!(?:{'|'.join(map(str, sorted(used)))})/)\d+/")
    for slots, root, tip, incidence, foils, controls in SURFACES:
        semilen, sweep, dihedral = segment(root, tip)
        for slot in slots:
            side = -1 if slot % 2 == 0 and len(slots) == 2 else 1
            w = f"_wing/{slot}"
            x, y, z = qc(root)
            p.set(w, Croot=root[3], Ctip=tip[3], semilen_SEG=semilen, sweep_design=sweep,
                  dihed_design=dihedral, part_x=float(side * x), part_y=y, part_z=z, els=10,
                  afl_file_1=foils[0], afl_file_2=foils[1], afl_file_3=foils[2],
                  part_specs_eq=1, part_specs_invis=invisible,
                  foil_rat_mid_inner=0.2, foil_rat_mid_outer=0.8, foil_rat_rot=0.1, foil_rat_tip=0.9)
            for i in range(11):
                p[f"{w}/_chord_for_RIB/{i}"] = root[3] + (tip[3] - root[3]) * i / 10
                p[f"{w}/_c_rat_for_RIB/{i}"] = 1.0
                p[f"{w}/_c_off_for_RIB/{i}"] = 0.0
            p.zero(rf"{w}/_locked/\d")
            p.zero(rf"{w}/_inc_\w+/\d")
            for i in range(10):
                p[f"{w}/_incidence/{i}"] = incidence[0] + (incidence[1] - incidence[0]) * i / 9
                centre = root[0] + (i + 0.5) / 10 * (tip[0] - root[0])
                for control in CONTROLS:
                    lo, hi = controls.get(control, (1e9, -1e9))
                    p[f"{w}/_{control}/{i}"] = int(lo <= centre <= hi)
            wing_geometry(p, slot, side, root, tip, dihedral)


def build_body(p, slot, stations, origin, engine, cd, radius, invisible):
    b = f"_body/{slot}"
    p.zero(rf"{b}/_geo_xyz/\d")
    p.zero(rf"{b}/_locked/\d")
    for i, (z, bottom, top, half) in enumerate(stations):
        centre, ry = (top + bottom) / 2, (top - bottom) / 2
        for j in range(18):
            angle = math.radians(j * 22.5 if j <= 8 else 180 + (j - 9) * 22.5)
            point = (half * math.sin(angle), centre + ry * math.cos(angle), z)
            for k in range(3):
                p[f"{b}/_geo_xyz/{i},{j},{k}"] = float(point[k])
    p.set(b, part_x=float(origin[0]), part_y=float(origin[1]), part_z=float(origin[2]),
          part_the=0.0, part_psi=0.0, part_phi=0.0, part_cd=cd, part_rad=radius,
          s_dim=len(stations), r_dim=18, engn_for_body=engine, gear_for_body=-1,
          part_specs_eq=1, part_specs_invis=invisible)


def build_gear(p):
    for n, g in enumerate(GEAR):
        key = f"_gear/{n}"
        p.set(key, gear_type=3, gear_x=g["x"], gear_y=g["contact"] + g["radius"] + g["leg"], gear_z=g["z"],
              leg_len=g["leg"], tire_radius=g["radius"], tire_swidth=g["width"], tire_psi=g["psi"],
              strut_preload_def=g["preload"][0], strut_preload_frc=g["preload"][1],
              strut_max_wgt_def=g["max"][0], strut_max_wgt_frc=g["max"][1],
              gear_brakes=g["brakes"], gear_can_retract=1, gear_renders_geo=0, gear_castors=0,
              steerdeg_lospeed=g["steer"][0], steerdeg_hispeed=g["steer"][1], cyc_time=12.0, damp=8000.0,
              lonR=g["lonR"], latR=g["latR"], lonE=g["lonE"], latE=0.0, axiE=0.0, axiR=0.0,
              eagle_claw_deg=0.0, strut_comp=0.0)
    for n in range(3, 10):
        p.drop(rf"_gear/{n}/(?!_gear_type$)")
        p[f"_gear/{n}/_gear_type"] = 0


def build_acf_settings(p):
    height, pitch = static_attitude()
    mac = mean_chord()[0]
    fuel = sum(t[1] for t in TANKS) * FUEL_DENSITY
    scalar = dict(
        ICAO="A20N", name="A320neo (A32X)", descrip="Airbus A320-251N, CFM LEAP-1A26 - FlyByWire A32NX conversion",
        author="FlyByWire Simulations (aircraft); A32X X-Plane conversion", studio="A32X",
        manufacturer="Airbus", callsign="Airbus", tailnum="D-AXLR", version="0.1-dev",
        # speeds
        Vso_kts=116.0, Vs_kts=145.0, Vfe1_kts=230.0, Vfem_kts=177.0, Vle_kts=280.0, Vno_kts=340.0,
        Vne_kts=350.0, Mmo=0.82, max_mach_eff=0.89, Vmca_kts=110.0, snd_kias=350.0,
        hdng_max_full_def_KIAS=160.0,
        # weights and balance
        m_empty=M_EMPTY, m_max=M_MAX, m_fuel_max_tot=fuel, m_jett=0.0,
        cgX_lft=-0.5, cgX_rgt=0.5, cgY=CG_Y, cgZ=CG_Z, cgZ_fwd=CG_Z_FWD, cgZ_aft=CG_Z_AFT, cg_in_mac=1,
        average_mac_acf=mac, Jxx_unitmass=J_PITCH, Jyy_unitmass=J_YAW, Jzz_unitmass=J_ROLL,
        h_eqlbm=height, the_eqlbm=round(pitch, 4),
        rad_alt_offset=GEAR[1]["contact"] - RAD_ALT_Y,
        # engines
        num_engn=2, num_xmsn=2, num_generators=2, num_batteries=2, num_buses=2,
        thrust_max_limit=THRUST_LBF, bypass_ratio=11.0, fan_rpm_for_n1_100=3856.0, face_jet=27.0,
        reverser_area=12.0, throt_max_rev=0.6, spool_time_compressor_jet=4.0,
        jet_Mach_climb=0.5, jet_Mach_hicrz=0.78, jet_Mach_locrz=0.5,
        jet_SFC_takeoff=0.29, jet_SFC_climb=0.44, jet_SFC_hicrz=0.54, jet_SFC_locrz=0.46,
        APU_spoolup_time=50.0, APU_spooldn_time=60.0, max_EGT=1060.0, max_ITT=1060.0,
        # flight controls (degrees)
        ailn1_up=25.0, ailn1_dn=25.0, ailn2_up=25.0, ailn2_dn=25.0, ailn1_sbrk=0.0, ailn2_sbrk=0.0,
        ailn1_cratR=0.25, ailn1_cratT=0.25, elev1_up=30.0, elev1_dn=17.0, elev2_up=30.0, elev2_dn=17.0,
        elev1_cratR=0.27, elev1_cratT=0.30, rudd1_lf=30.0, rudd1_rt=30.0, rudd2_lf=30.0, rudd2_rt=30.0,
        rudd1_cratR=0.30, rudd1_cratT=0.33, stab_trim_up=13.5, stab_trim_dn=4.0,
        sbrk1_up_flit=0.0, sbrk1_up_grnd=50.0, sbrk1_cratR=0.14, sbrk1_cratT=0.14,
        spoi1_up=35.0, spoi1_with_flit_sbrk=40.0, spoi1_with_grnd_sbrk=50.0,
        spoi2_up=35.0, spoi2_with_flit_sbrk=40.0, spoi2_with_grnd_sbrk=50.0,
        spoi1_cratR=0.14, spoi1_cratT=0.16, speedbrake_ext_time=1.5, speedbrake_ret_time=1.5,
        # high lift: handle 0, 1, 2, 3, FULL
        flap_detents=4, flap_ext_time=20.0, flap_ret_time=20.0, slat_ext1_time=20.0, slat_ext2_time=20.0,
        slat_ret1_time=20.0, slat_ret2_time=20.0, slat1_dn_max_deg=27.0, slat2_dn_max_deg=27.0,
        flap1_cl=1.25, flap1_cd=0.07, flap1_cm=-0.45, flap1_cratR=0.23, flap1_cratT=0.26,
        flap2_cl=1.25, flap2_cd=0.07, flap2_cm=-0.45, flap2_cratR=0.23, flap2_cratT=0.26,
        wing_mid_dihed_per_g=1.0, wing_frac_fuel=0.3, wing_frac_mass=0.12,
        hyd_gear_fail_speed=285.0,
    )
    for key, value in scalar.items():
        if f"acf/_{key}" not in p.data:
            sys.exit(f"scaffold has no acf/_{key}")
        p[f"acf/_{key}"] = value

    for n, angle in enumerate((0, 10, 15, 20, 40, 0, 0, 0, 0, 0, 0, 0)):
        p[f"acf/_flap1_dn/{n}"] = float(angle)
        p[f"acf/_flap2_dn/{n}"] = float(angle)
    for n, ratio in enumerate((0, 18 / 27, 22 / 27, 22 / 27, 1, 0, 0, 0, 0, 0, 0, 0)):
        p[f"acf/_slat1_dn/{n}"] = float(ratio)
        p[f"acf/_slat2_dn/{n}"] = float(ratio)

    p.vector("acf/_pe_xyz", EYE)
    p.vector("acf/_pe_xyz_copilot", (-EYE[0], EYE[1], EYE[2]))
    p.vector("acf/_EFIS_camera_xyz", (EYE[0], EYE[1] - 1.2, EYE[2] - 1.0))
    p.vector("acf/_rad_alt_sens_xyz", (0, RAD_ALT_Y, 15.0))
    p.vector("acf/_spot1_3d_xyz", (0, 9.0, -36.0))
    p.vector("acf/_spot2_3d_xyz", (-1.9, 7.9, -37.6))
    p.vector("acf/_spot3_3d_xyz", (1.9, 7.9, -37.6))
    p.vector("acf/_wate_xyz", (0, 0, CG_Z))
    p.vector("acf/_jett_xyz", (0, 0, CG_Z))
    # ground service points: doors, cargo holds, fuel panel, towbar
    for key, point in dict(board_1=(-6.4, 2.4, -28.0), board_2=(-6.0, 2.4, 57.0), food_1=(6.4, 2.4, -28.0),
                           food_2=(6.0, 2.4, 57.0), crew_1=(-6.4, 2.4, -28.0), crew_2=(-6.0, 2.4, 57.0),
                           bagg_1=(5.5, -0.5, -12.0), bagg_2=(5.5, -0.5, 24.0), bagg_3=(5.0, 0.0, 42.0),
                           bagg_4=(5.0, 0.0, 42.0), fuel_1=(35.0, 2.0, 15.0), fuel_2=(-35.0, 2.0, 15.0),
                           ground_pwr=(3.0, -2.0, -30.0), push_back=(0.0, -7.5, -27.4),
                           get_tow=(0.0, -7.5, -27.4), get_tow_new=(0.0, -7.5, -27.4)).items():
        if f"acf/_{key}/0" in p.data:
            p.vector(f"acf/_{key}", point)

    # fuel tanks
    total = sum(t[1] for t in TANKS)
    for n in range(9):
        name, gallons, xyz = TANKS[n] if n < len(TANKS) else (f"unused {n}", 0, (0.0, 0.0, 0.0))
        p[f"acf/_tank_name/{n}"] = name
        p[f"acf/_tank_rat/{n}"] = gallons / total
        p[f"acf/_tank_role/{n}"] = 0
        for k in range(3):
            p[f"acf/_tank_xyz/{n},{k}"] = float(xyz[k])
            p[f"acf/_tank_xyz_full/{n},{k}"] = float(xyz[k])

    # payload stations (FBW): name, max lb, z, y, cargo
    stations = [("Cabin rows 1-6", 6670, -20.5, 5.0, 0), ("Cabin rows 7-13", 7780, -1.5, 5.1, 0),
                ("Cabin rows 14-21", 8880, 16.6, 5.3, 0), ("Cabin rows 22-29", 8880, 35.6, 5.5, 0),
                ("Forward hold", 7500, -17.3, 0.9, 1), ("Aft hold container", 5350, 24.1, 1.0, 1),
                ("Aft hold baggage", 4650, 34.1, 1.2, 1), ("Bulk hold", 3300, 42.4, 1.4, 1),
                ("Flight deck", 400, -36.0, 5.0, 0)]
    for n, (name, limit, z, y, role) in enumerate(stations):
        p[f"acf/_fixed_name/{n}"] = name
        p[f"acf/_fixed_max/{n}"] = float(limit)
        p[f"acf/_fixed_role/{n}"] = role
        for k, value in enumerate((0.0, y, z)):
            p[f"acf/_fixed_ref/{n},{k}"] = float(value)

    # two engines, two generators
    for n in range(16):
        p[f"acf/_hyd_engn_pump_0123/{n}"] = n + 1 if n < 2 else 0
        if f"acf/_bus_eng_is_on/{n}" in p.data:
            p[f"acf/_bus_eng_is_on/{n}"] = 0
    for n in range(8):
        p[f"acf/_bus_gen_is_on/{n}"] = {0: 1, 1: 2}.get(n, 3)
        p[f"acf/_bus_bat_is_on/{n}"] = 3
    p.drop(r"acf/_ann_wav_file/\d")
    p["acf/_ann_wav_file/count"] = 0


def build_parts(p, invisible):
    build_wings(p, invisible)

    p.drop(r"_body/(?!(?:0|21|22)/)\d+/")
    build_body(p, 0, FUSELAGE, (0, 0, 0), -1, 0.085, 6.6, invisible)
    for engine, slot in enumerate((21, 22)):
        side = -1 if engine == 0 else 1
        build_body(p, slot, NACELLE, (side * ENGINE_X, ENGINE_Y, ENGINE_Z), engine, 0.1, 4.1, invisible)

    p.drop(r"_(engn|prop|blad)/(?!(?:0|1)/)\d+/")
    for n in range(2):
        side = -1 if n == 0 else 1
        p.set(f"_engn/{n}", part_x=side * ENGINE_X, part_y=ENGINE_Y, part_z=ENGINE_Z, part_the=0.0,
              part_psi=0.0, thrust_max_limit=THRUST_LBF, type="JET_2SPOOL")
        p[f"_prop/{n}/_prop_dir"] = 1.0

    build_gear(p)

    lights = [(0.0, 11.7, 8.0), (-7.0, 0.5, 2.0), (7.0, 0.5, 2.0), (0.0, -4.5, -27.4)]
    for n, point in enumerate(lights):
        for axis, value in zip("xyz", point):
            p[f"_lite/{n}/_v10_att_{axis}_acf_prt_ref"] = value


def read_manifest(out):
    path = out / "objects/manifest.json"
    if not path.exists():
        return []
    entries = []
    for entry in json.loads(path.read_text())["objects"]:
        file, role = entry["file"], entry["role"]
        if role not in OBJECT_FLAGS:
            sys.exit(f"manifest.json: unknown role {role!r} for {file}")
        entries.append((file.removeprefix("objects/"), role))
    return entries


def attach_objects(p, entries):
    p.drop(r"_obja/")
    for n, (file, role) in enumerate(entries):
        flags, internal = OBJECT_FLAGS[role]
        p.set(f"_obja/{n}", obj_flags=flags, v10_att_body=-1, v10_att_file_stl=file, v10_att_gear=-1,
              v10_att_phi_ref=0.0, v10_att_psi_ref=0.0, v10_att_the_ref=0.0, v10_att_wing=-1,
              v10_att_x_acf_prt_ref=0.0, v10_att_y_acf_prt_ref=0.0, v10_att_z_acf_prt_ref=0.0,
              v10_is_internal=internal, v10_steers_with_gear=0)
    p["_obja/count"] = len(entries)


# --- side files --------------------------------------------------------------
def vrconfig():
    x, y, z = (v * 0.3048 for v in EYE)
    text = "A\n1100\nVRCONFIG\n\n# PRESET_XYZ = the .acf pilot eye points in metres.\nREF_POINT_ACF\n"
    for title, side in (("Captain's Seat", -1), ("First Officer's Seat", 1)):
        lo, hi = sorted((0.0, side * 1.10))
        text += (f"\nBEGIN_TELEPORT_HOTSPOT SITTING {title}\n"
                 f"\tAABB {lo:.2f} {y - 1.8:.2f} {z - 0.9:.2f} {hi:.2f} {y + 0.5:.2f} {z + 0.35:.2f}\n"
                 f"\tPRESET_XYZ {side * abs(x):.6f} {y:.6f} {z:.6f}\n"
                 "\tPRESET_PSI 0.0\n\tPRESET_THE -6.0\n\tPRESET_PHI 0.0\nEND_TELEPORT_HOTSPOT\n")
    return text


def icons(out):
    try:
        from PIL import Image, ImageDraw
    except ImportError:
        print("Pillow not installed: icons skipped")
        return
    width, height, scale = 1600, 900, 7.3
    image = Image.new("RGB", (width, height))
    draw = ImageDraw.Draw(image)
    for row in range(height):
        t = row / height
        draw.line([(0, row), (width, row)], fill=(int(30 + 90 * t), int(70 + 100 * t), int(125 + 90 * t)))

    def xy(x, z):                       # plan view, nose to the left
        return (width / 2 + (z - 17) * scale, height / 2 + x * scale)

    white = (240, 243, 247)
    for slots, root, tip, *_rest in SURFACES:
        if slots == (10,):
            continue
        for side in (-1, 1):
            draw.polygon([xy(side * root[0], root[2]), xy(side * tip[0], tip[2]),
                          xy(side * tip[0], tip[2] + tip[3]), xy(side * root[0], root[2] + root[3])], fill=white)
    for side in (-1, 1):
        draw.rounded_rectangle([xy(side * ENGINE_X - 4, -8), xy(side * ENGINE_X + 4, 6)], radius=30,
                               fill=(200, 206, 214))
    outline = [xy(-s[3], s[0]) for s in FUSELAGE] + [xy(s[3], s[0]) for s in reversed(FUSELAGE)]
    draw.polygon(outline, fill=(252, 253, 255), outline=(120, 135, 155))
    draw.line([xy(0, 54), xy(0, 76)], fill=(0, 190, 200), width=14)
    image.resize((800, 450), Image.LANCZOS).save(out / f"{NAME}_icon11.png", optimize=True)
    image.resize((190, 107), Image.LANCZOS).crop((8, 0, 182, 107)).save(out / f"{NAME}_icon11_thumb.png")


ATTRIBUTION = """# Flight model attribution

`a320neo.acf` is generated by tools/acf/build_acf.py from the A380X-XP12 ACF, whose
scaffold is mSparks43/747-400 (revision 041c9ffa4b2b0c72a4aad36643759b7cace836c0),
licensed CC BY-NC-SA 4.0. The 747 geometry, engines and gear were replaced. The
generated ACF is shared under CC BY-NC-SA 4.0 (non-commercial).

Aircraft data: FlyByWire Simulations A32NX (https://github.com/flybywiresim/aircraft).
Airfoils in airfoils/ are X-Plane's own (Laminar Research), for use with X-Plane.
No affiliation with or endorsement by Airbus, FlyByWire, Laminar Research or the
scaffold authors is implied.
"""

PREFS = """I
10 Version
atc/_acf_make_ AIRBUS
atc/_acf_model_ A-320
atc/_acf_tailnumber_ D-AXLR
"""


def main():
    parser = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    parser.add_argument("--xplane", type=Path, default=DEFAULT_XP)
    parser.add_argument("--scaffold", type=Path, help="ACF to start from")
    parser.add_argument("--out", type=Path, help="aircraft folder")
    args = parser.parse_args()
    scaffold = args.scaffold or args.xplane / SCAFFOLD
    out = args.out or args.xplane / FOLDER

    header, data = read_props(scaffold)
    p = Props(data)
    entries = read_manifest(out)
    # Without converted models the X-Plane drawn shapes stay visible.
    invisible = int(any(role == "exterior" for _, role in entries))
    build_acf_settings(p)
    build_parts(p, invisible)
    attach_objects(p, entries)

    out.mkdir(parents=True, exist_ok=True)
    body = [f"P {k} {p.data[k]}" for k in sorted(p.data)]        # Plane Maker's order
    tail = ["PROPERTIES_END", "PANEL_2D_BEGIN", "PANEL_2D_END", "PANEL_3D_BEGIN", "PANEL_3D_END"]
    (out / f"{NAME}.acf").write_text("\n".join(header + body + tail) + "\n", encoding="latin-1")

    (out / f"{NAME}_vrconfig.txt").write_text(vrconfig())
    (out / f"{NAME}_cockpit.obj").write_text("I\n800\nOBJ\n\nTEXTURE\nPOINT_COUNTS 0 0 0 0\n")
    if not (out / f"{NAME}_prefs.txt").exists():
        (out / f"{NAME}_prefs.txt").write_text(PREFS)
    (out / "airfoils").mkdir(exist_ok=True)
    for foil in sorted({v for k, v in p.data.items() if "_afl_file" in k}):
        shutil.copyfile(args.xplane / "Airfoils" / foil, out / "airfoils" / foil)
    (out / "ATTRIBUTION-flight-model.md").write_text(ATTRIBUTION)
    icons(out)

    print(f"wrote {out / (NAME + '.acf')}: {len(body)} properties, {len(entries)} attached objects")
    if not entries:
        print("no objects/manifest.json yet: re-run after the models are converted")
    import validate_acf
    sys.exit(validate_acf.validate(out, args.xplane))


if __name__ == "__main__":
    sys.dont_write_bytecode = True
    main()
