#!/usr/bin/env python3
# SPDX-License-Identifier: GPL-3.0-or-later
"""Writes the variable set of an airborne A320 for the offline display test (a32x-display-host --test).

    scenario.py out.json [climb|ground|cold]
"""
import json
import struct
import sys


def word(value, ssm=3):
    """An ARINC 429 word as FlyByWire stores it: float32 bits plus the sign/status matrix above them."""
    return float(struct.unpack("<I", struct.pack("<f", value))[0] + ssm * 2 ** 32)


NCD = word(0, 1)


def scenario(kind):
    air = kind == "climb"
    powered = kind != "cold"
    v = {}
    for bus in ["AC_1", "AC_2", "AC_ESS", "AC_ESS_SHED", "DC_1", "DC_2", "DC_ESS", "DC_ESS_SHED", "DC_BAT",
                "DC_HOT_1", "DC_HOT_2", "AC_GND_FLT_SVC", "DC_GND_FLT_SVC"]:
        v[f"L:A32NX_ELEC_{bus}_BUS_IS_POWERED"] = int(powered)
    for i in range(80, 99):
        v[f"A:LIGHT POTENTIOMETER:{i}"] = 1.0
    ias, alt, hdg = (250, 12000, 90) if air else (0, 1416, 160)
    lat, lon = 47.4582, 8.5555
    n1, n2, egt, ff = (84.2, 93.5, 712, 1320) if air else (19.6, 58.9, 410, 290)
    v.update({
        "A:AIRSPEED INDICATED": ias, "A:AIRSPEED MACH": 0.47 if air else 0, "A:AIRSPEED TRUE": 298 if air else 0,
        "A:INDICATED ALTITUDE": alt, "A:INDICATED ALTITUDE:3": alt, "A:INDICATED ALTITUDE:4": alt,
        "A:PLANE ALTITUDE": alt, "A:PLANE ALT ABOVE GROUND": 10600 if air else 0,
        "A:PLANE HEADING DEGREES TRUE": hdg + 3, "A:PLANE HEADING DEGREES MAGNETIC": hdg,
        "A:PLANE LATITUDE": lat, "A:PLANE LONGITUDE": lon, "A:PLANE PITCH DEGREES": -2.5 if air else 0,
        "A:GPS GROUND SPEED": 310 if air else 0, "A:GROUND VELOCITY": 310 if air else 0,
        "A:GPS GROUND TRUE TRACK": hdg + 5, "A:SIM ON GROUND": int(not air), "A:GEAR IS ON GROUND": int(not air),
        "A:ENG COMBUSTION:1": 1, "A:ENG COMBUSTION:2": 1, "A:GENERAL ENG COMBUSTION:1": 1,
        "A:GENERAL ENG COMBUSTION:2": 1, "A:TURB ENG N2:1": n2, "A:TURB ENG N2:2": n2, "A:ENG N2 RPM:1": n2,
        "A:ENG N2 RPM:2": n2, "A:ENG OIL PRESSURE:1": 46, "A:ENG OIL PRESSURE:2": 45,
        "A:ENG OIL QUANTITY:1": 82, "A:ENG OIL QUANTITY:2": 80, "A:GENERAL ENG OIL TEMPERATURE:1": 92,
        "A:GENERAL ENG OIL TEMPERATURE:2": 94, "A:TURB ENG VIBRATION:1": 1.2, "A:TURB ENG VIBRATION:2": 0.9,
        "A:FUEL TANK CENTER QUANTITY": 600, "A:FUEL TANK LEFT MAIN QUANTITY": 1500,
        "A:FUEL TANK RIGHT MAIN QUANTITY": 1500, "A:FUEL TANK LEFT AUX QUANTITY": 228,
        "A:FUEL TANK RIGHT AUX QUANTITY": 228, "A:FUEL WEIGHT PER GALLON": 3.039, "A:TOTAL WEIGHT": 66400,
        "A:EMPTY WEIGHT": 42500, "A:CG PERCENT": 0.27, "A:AMBIENT TEMPERATURE": -9 if air else 12,
        "A:AMBIENT PRESSURE": 645 if air else 963, "A:AMBIENT WIND DIRECTION": 270, "A:AMBIENT WIND VELOCITY": 25,
        "A:KOHLSMAN SETTING HG:1": 1013.25, "A:KOHLSMAN SETTING MB:3": 1013.25,
        "A:TRANSPONDER CODE:1": 0x2000, "A:COM ACTIVE FREQUENCY:3": 121.5,
        "E:ZULU TIME": 36840, "E:ZULU DAY OF MONTH": 13, "E:ZULU MONTH OF YEAR": 12, "E:ZULU YEAR": 2026,
        "E:TIME OF DAY": 1, "A:CAMERA STATE": 2,
    })
    for i in (1, 2):
        v.update({
            f"L:A32NX_ENGINE_N1:{i}": n1, f"L:A32NX_ENGINE_N2:{i}": n2, f"L:A32NX_ENGINE_EGT:{i}": egt,
            f"L:A32NX_ENGINE_FF:{i}": ff, f"L:A32NX_ENGINE_STATE:{i}": 1, f"L:A32NX_FADEC_POWERED_ENG{i}": 1,
            f"L:A32NX_AUTOTHRUST_TLA:{i}": 25 if air else 0, f"L:A32NX_AUTOTHRUST_TLA_N1:{i}": 86.3 if air else 19.6,
            f"L:A32NX_AUTOTHRUST_N1_COMMANDED:{i}": n1,
        })
    v.update({
        "L:A32NX_ENGINE_IDLE_N1": 19.6, "L:A32NX_AUTOTHRUST_THRUST_LIMIT": 86.3,
        "L:A32NX_AUTOTHRUST_THRUST_LIMIT_TYPE": 1 if air else 0, "L:A32NX_AUTOTHRUST_STATUS": 2 if air else 0,
        "L:A32NX_AUTOTHRUST_MODE": 7 if air else 0, "L:A32NX_AUTOPILOT_ACTIVE": int(air),
        "L:A32NX_AUTOPILOT_1_ACTIVE": int(air), "L:A32NX_FMA_VERTICAL_MODE": 31 if air else 0,
        "L:A32NX_FMA_LATERAL_MODE": 30 if air else 0, "L:A32NX_FWC_FLIGHT_PHASE": 6 if air else 2,
        "L:A32NX_FWC_SKIP_STARTUP": 1, "L:A32NX_FMGC_FLIGHT_PHASE": 2 if air else 0,
        "L:A32NX_TOTAL_FUEL_QUANTITY": 4056, "L:A32NX_ECAM_SD_CURRENT_PAGE_INDEX": 0,
        "L:A32NX_EFIS_L_ND_MODE": 3, "L:A32NX_EFIS_R_ND_MODE": 2, "L:A32NX_EFIS_L_ND_RANGE": 2,
        "L:A32NX_EFIS_R_ND_RANGE": 2, "L:XMLVAR_ENG_MODE_SEL": 1, "L:A32NX_IS_READY": 1,
        "L:A32NX_COLD_AND_DARK_SPAWN": 0, "L:A32NX_OVHD_INTLT_ANN": 1, "L:A32NX_RMP_L_TOGGLE_SWITCH": 1,
        "L:A32NX_RMP_R_TOGGLE_SWITCH": 1, "L:A32NX_EIS_DMC_SWITCHING_KNOB": 1,
        "L:A32NX_PANEL_DCDU_L_BRIGHTNESS": 1, "L:A32NX_PANEL_DCDU_R_BRIGHTNESS": 1,
        "L:A32NX_MCDU_L_BRIGHTNESS": 8, "L:A32NX_MCDU_R_BRIGHTNESS": 8,
        "L:A32NX_ELEC_BAT_1_POTENTIAL": 28.1, "L:A32NX_ELEC_BAT_2_POTENTIAL": 28.0,
    })
    pitch, roll = (-2.5, 0.0) if air else (0.0, 0.0)
    for n in (1, 2, 3):
        a, ir, adirs = f"L:A32NX_ADIRS_ADR_{n}_", f"L:A32NX_ADIRS_IR_{n}_", powered
        if not adirs:
            continue
        for name, value in {
            "ALTITUDE": alt, "BARO_CORRECTED_ALTITUDE_1": alt, "BARO_CORRECTED_ALTITUDE_2": alt,
            "BAROMETRIC_VERTICAL_SPEED": 1800 if air else 0, "COMPUTED_AIRSPEED": ias, "MACH": 0.47 if air else 0,
            "TRUE_AIRSPEED": 298 if air else 0, "STATIC_AIR_TEMPERATURE": -9, "TOTAL_AIR_TEMPERATURE": 2,
            "MAXIMUM_AIRSPEED": 350, "INTERNATIONAL_STANDARD_ATMOSPHERE_DELTA": 0, "ANGLE_OF_ATTACK": 3,
            "CORRECTED_AVERAGE_STATIC_PRESSURE": 1013.25,
        }.items():
            v[a + name] = word(value)
        for name, value in {
            "PITCH": pitch, "ROLL": roll, "HEADING": hdg, "TRUE_HEADING": hdg + 3, "TRACK": hdg + 2,
            "TRUE_TRACK": hdg + 5, "GROUND_SPEED": 310 if air else 0, "VERTICAL_SPEED": 1800 if air else 0,
            "LATITUDE": lat, "LONGITUDE": lon, "DRIFT_ANGLE": 2, "FLIGHT_PATH_ANGLE": 3.3 if air else 0,
            "BODY_LATERAL_ACC": 0, "BODY_NORMAL_ACC": 1, "BODY_LONGITUDINAL_ACC": 0, "MAINT_WORD": 0,
            "WIND_SPEED": 25, "WIND_DIRECTION": 270, "PITCH_ATT_RATE": 0, "ROLL_ATT_RATE": 0, "HEADING_RATE": 0,
            "BODY_PITCH_RATE": 0, "BODY_ROLL_RATE": 0, "BODY_YAW_RATE": 0,
        }.items():
            v[ir + name] = word(value)
        v[ir + "WIND_SPEED_BNR"] = word(25)
        v[ir + "WIND_DIRECTION_BNR"] = word(270)
    for n in (1, 2):
        p = f"L:A32NX_FAC_{n}_"
        v[p + "HEALTHY"] = 1
        for name, value in {"V_LS": 142, "V_MAN": 196, "V_MAX": 350, "V_STALL_WARN": 124,
                            "V_ALPHA_PROT": 134, "V_ALPHA_LIM": 126, "SPEED_TREND": 4,
                            "ESTIMATED_SIDESLIP": 0, "DISCRETE_WORD_1": 0, "DISCRETE_WORD_2": 0,
                            "DISCRETE_WORD_3": 0, "DISCRETE_WORD_4": 0, "DISCRETE_WORD_5": 0}.items():
            v[p + name] = word(value)
        for name in ("V_3", "V_4", "V_FE_NEXT", "SIDESLIP_TARGET"):
            v[p + name] = NCD
        v[f"L:A32NX_RA_{n}_RADIO_ALTITUDE"] = NCD if air else word(-5)
        v[f"L:A32NX_SFCC_{n}_FLAP_ACTUAL_POSITION_WORD"] = word(0)
        v[f"L:A32NX_SFCC_{n}_SLAT_ACTUAL_POSITION_WORD"] = word(0)
        v[f"L:A32NX_SFCC_{n}_SLAT_FLAP_SYSTEM_STATUS_WORD"] = word(float(1 << 16))
        v[f"L:A32NX_FM{n}_EIS_DISCRETE_WORD_2"] = word(0)
    # FCU (the Rust FCU computer publishes these)
    v.update({
        "L:A32NX_FCU_HEALTHY": 1, "L:A32NX_FCU_SELECTED_ALTITUDE": word(24000), "L:A32NX_FCU_SELECTED_AIRSPEED": NCD,
        "L:A32NX_FCU_SELECTED_HEADING": word(120), "L:A32NX_FCU_SELECTED_TRACK": NCD,
        "L:A32NX_FCU_SELECTED_VERTICAL_SPEED": NCD, "L:A32NX_FCU_SELECTED_FPA": NCD,
        "L:A32NX_FCU_DISCRETE_WORD_1": word(0), "L:A32NX_FCU_DISCRETE_WORD_2": word(0),
        "L:A32NX_FCU_ATS_DISCRETE_WORD": word(0), "L:A32NX_FCU_ATS_FMA_DISCRETE_WORD": word(0),
        "L:A32NX_FCU_AFS_DISPLAY_SPD_MACH_VALUE": 250, "L:A32NX_FCU_AFS_DISPLAY_SPD_MACH_MANAGED": 1,
        "L:A32NX_FCU_AFS_DISPLAY_HDG_TRK_VALUE": 120, "L:A32NX_FCU_AFS_DISPLAY_ALT_VALUE": 24000,
        "L:A32NX_FCU_AFS_DISPLAY_VS_FPA_DASHES": 1,
    })
    for side in ("L", "R"):
        v[f"L:A32NX_FCU_EFIS_{side}_DISPLAY_BARO_VALUE"] = 1013
        v[f"L:A32NX_FCU_EFIS_{side}_DISPLAY_BARO_VALUE_MODE"] = 2
        v[f"L:A32NX_FCU_EFIS_{side}_DISPLAY_BARO_MODE"] = 1
    for side in ("LEFT", "RIGHT"):
        v[f"L:A32NX_FCU_{side}_EIS_BARO_HPA"] = word(1013.25)
        v[f"L:A32NX_FCU_{side}_EIS_BARO"] = word(29.92)
        # bit 28 = QNH; ND mode ARC (bit 14) and range 40 (bit 27) on word 2
        v[f"L:A32NX_FCU_{side}_EIS_DISCRETE_WORD_1"] = word(float(1 << 27))
        v[f"L:A32NX_FCU_{side}_EIS_DISCRETE_WORD_2"] = word(float((1 << 13) | (1 << 26)))
    return v


if __name__ == "__main__":
    with open(sys.argv[1], "w") as f:
        json.dump(scenario(sys.argv[2] if len(sys.argv) > 2 else "climb"), f, indent=1)
