#!/usr/bin/env python3
# SPDX-License-Identifier: GPL-3.0-or-later
"""MSFS facility records built from X-Plane's navigation data, for the A32NX flight management code.

    navdata.py <X-Plane root>

Reads one JSON request per line ({"view", "id", "op", "args"}) and answers "<view> <id> <json>".
Data comes from "Custom Data" when it holds the file (as X-Plane does), else "Resources/default data".
Nothing is copied or cached on disk.
"""
import json
import math
import os
import sys

FT = 0.3048
NM = 1852.0
LEG_TYPES = {name: i + 1 for i, name in enumerate(
    "AF CA CD CF CI CR DF FA FC FD FM HA HF HM IF PI RF TF VA VD VI VM VR".split())}
DESIGNATORS = {"": 0, "L": 1, "R": 2, "C": 3, "W": 4, "A": 5, "B": 6}
APPROACH_TYPES = {"P": 1, "V": 2, "N": 3, "I": 4, "L": 5, "U": 6, "X": 7, "D": 8, "Q": 9, "R": 10, "H": 10,
                  "B": 11, "G": 4, "J": 10, "S": 2, "T": 2, "F": 10}


def distance(a, b):
    p1, p2 = math.radians(a[0]), math.radians(b[0])
    dl = math.radians(b[1] - a[1])
    h = math.sin((p2 - p1) / 2) ** 2 + math.cos(p1) * math.cos(p2) * math.sin(dl / 2) ** 2
    return 2 * 6371000.0 * math.asin(min(1.0, math.sqrt(h)))


def bearing(a, b):
    p1, p2 = math.radians(a[0]), math.radians(b[0])
    dl = math.radians(b[1] - a[1])
    y = math.sin(dl) * math.cos(p2)
    x = math.cos(p1) * math.sin(p2) - math.sin(p1) * math.cos(p2) * math.cos(dl)
    return math.degrees(math.atan2(y, x)) % 360


def project(a, brg, metres):
    d, b, p1 = metres / 6371000.0, math.radians(brg), math.radians(a[0])
    p2 = math.asin(math.sin(p1) * math.cos(d) + math.cos(p1) * math.sin(d) * math.cos(b))
    l2 = math.radians(a[1]) + math.atan2(math.sin(b) * math.sin(d) * math.cos(p1),
                                         math.cos(d) - math.sin(p1) * math.sin(p2))
    return (math.degrees(p2), (math.degrees(l2) + 540) % 360 - 180)


def make_icao(kind, region="", airport="", ident=""):
    if kind == "A":
        region = airport = ""
    return f"{kind}{region:<2.2}{airport:<4.4}{ident:<5.5}"


def struct(icao):
    return {"__Type": "JS_ICAO", "type": icao[0].strip(), "region": icao[1:3].strip(),
            "airport": icao[3:7].strip(), "ident": icao[7:12].strip()}


EMPTY_ICAO = " " * 12


def with_icao(record, icao):
    record["icao"] = icao
    record["icaoStruct"] = struct(icao)
    return record


class NavData:
    def __init__(self, root):
        self.dirs = [os.path.join(root, "Custom Data"), os.path.join(root, "Resources", "default data")]
        self.fixes = None
        self.navaids = None
        self.airports = None
        self.airways = None
        self.holds = None
        self.procedures = {}

    def path(self, name):
        for directory in self.dirs:
            p = os.path.join(directory, name)
            if os.path.isfile(p):
                return p
        return None

    def lines(self, name):
        p = self.path(name)
        if not p:
            return
        with open(p, encoding="utf-8", errors="replace") as f:
            next(f, None)
            next(f, None)
            for line in f:
                yield line

    # ------------------------------------------------------------------ indexes
    def load_fixes(self):
        if self.fixes is None:
            self.fixes = {}
            for line in self.lines("earth_fix.dat"):
                p = line.split(None, 6)
                if len(p) < 5:
                    continue
                try:
                    lat, lon = float(p[0]), float(p[1])
                except ValueError:
                    continue
                self.fixes.setdefault(p[2], []).append((lat, lon, "" if p[3] == "ENRT" else p[3], p[4]))
        return self.fixes

    def load_navaids(self):
        """ident -> list of dicts for VOR/DME, NDB and ILS stations."""
        if self.navaids is None:
            self.navaids = {}
            stations = {}
            for line in self.lines("earth_nav.dat"):
                p = line.split(None, 11)
                if len(p) < 10 or not p[0].isdigit():
                    continue
                code = int(p[0])
                if code not in (2, 3, 4, 5, 6, 12, 13):
                    continue
                lat, lon, elev = float(p[1]), float(p[2]), float(p[3])
                freq, ident, airport, region = int(float(p[4])), p[7], "" if p[8] == "ENRT" else p[8], p[9]
                if code == 2:
                    name = " ".join(p[10:]).strip()
                    self.navaids.setdefault(ident, []).append(
                        {"kind": "N", "lat": lat, "lon": lon, "elev": elev, "freq": freq, "region": region,
                         "airport": airport, "range": float(p[5]), "name": name})
                    continue
                key = (ident, region, airport, freq)
                if code == 3:
                    s = stations.get(key) or stations.setdefault(key, {})
                    s.update(kind="V", lat=lat, lon=lon, elev=elev, freq=freq / 100, region=region, airport=airport,
                             ident=ident, range=float(p[5]), declination=float(p[6]),
                             name=" ".join(p[10:]).strip(), vor=True)
                elif code in (4, 5):
                    bearings = float(p[6])
                    magnetic = math.floor(bearings / 360)
                    true = bearings - magnetic * 360
                    rest = " ".join(p[10:]).split(None, 1)
                    s = stations.get(key) or stations.setdefault(key, {})
                    s.update(kind="V", lat=lat, lon=lon, elev=elev, freq=freq / 100, region=region, airport=airport,
                             ident=ident, range=float(p[5]), name=rest[1] if len(rest) > 1 else "ILS",
                             loc={"runway": rest[0] if rest else "", "true": true, "magnetic": magnetic % 360,
                                  "loc_only": code == 5})
                    s["declination"] = (true - magnetic + 180) % 360 - 180
                elif code == 6:
                    field = float(p[6])
                    angle = math.floor(field / 1000) / 100
                    s = stations.get(key) or stations.setdefault(key, {})
                    s["gs"] = {"lat": lat, "lon": lon, "elev": elev, "angle": angle}
                else:  # 12/13 DME
                    s = stations.get(key) or stations.setdefault(key, {})
                    s["dme"] = {"lat": lat, "lon": lon, "elev": elev}
                    if "kind" not in s:
                        s.update(kind="V", lat=lat, lon=lon, elev=elev, freq=freq / 100, region=region,
                                 airport=airport, ident=ident, range=float(p[5]),
                                 name=" ".join(p[10:]).strip(), declination=0.0)
            for s in stations.values():
                if "ident" in s:
                    self.navaids.setdefault(s["ident"], []).append(s)
        return self.navaids

    def load_airports(self):
        if self.airports is None:
            self.airports = {}
            for line in self.lines("earth_aptmeta.dat"):
                p = line.split()
                if len(p) < 8:
                    continue
                try:
                    lat, lon, elev = float(p[2]), float(p[3]), float(p[4])
                except ValueError:
                    continue
                tail = p[-2:]
                trans_alt = int(tail[0]) if tail[0].isdigit() else 0
                trans_level = int(tail[1][2:]) * 100 if tail[1].startswith("FL") and tail[1][2:].isdigit() else (
                    int(tail[1]) if tail[1].isdigit() else 0)
                self.airports[p[0]] = {"region": p[1], "lat": lat, "lon": lon, "elev": elev,
                                       "trans_alt": trans_alt, "trans_level": trans_level}
        return self.airports

    def load_airways(self):
        """(point) -> {airway name: (previous point, next point, level)}; a point is (ident, region, type)."""
        if self.airways is None:
            graph = {}
            for line in self.lines("earth_awy.dat"):
                p = line.split()
                if len(p) < 11:
                    continue
                a = (p[0], p[1], p[2])
                b = (p[3], p[4], p[5])
                for name in p[10].split("-"):
                    g = graph.setdefault(name, {})
                    g.setdefault(a, {})[b] = int(p[7])
                    g.setdefault(b, {})[a] = int(p[7])
            self.airways = {}
            for name, g in graph.items():
                seen = set()
                # walk every chain from an end so that "previous" and "next" agree along the whole airway
                for start in sorted(g, key=lambda n: (len(g[n]) != 1, n)):
                    if start in seen:
                        continue
                    chain, node = [], start
                    while node is not None and node not in seen:
                        seen.add(node)
                        chain.append(node)
                        node = next((n for n in sorted(g[node]) if n not in seen), None)
                    for i, node in enumerate(chain):
                        prev = chain[i - 1] if i else None
                        nxt = chain[i + 1] if i + 1 < len(chain) else None
                        level = g[node].get(nxt if nxt else prev, 1)
                        self.airways.setdefault(node, {})[name] = (prev, nxt, level)
        return self.airways

    def point_icao(self, point):
        ident, region, kind = point
        return make_icao({"11": "W", "2": "N", "3": "V"}.get(kind, "W"), region, "", ident)

    # ------------------------------------------------------------------ facilities
    def find_navaid(self, kind, region, airport, ident):
        best = None
        for s in self.load_navaids().get(ident, []):
            if s["kind"] != kind:
                continue
            if region and s["region"] != region:
                continue
            if airport and s["airport"] != airport:
                if best is None and not s["airport"]:
                    best = s
                continue
            return s
        return best

    def find_fix(self, region, airport, ident):
        best = None
        for lat, lon, terminal, reg in self.load_fixes().get(ident, []):
            if region and reg != region:
                continue
            if terminal == airport:
                return (lat, lon, terminal, reg)
            best = best or (lat, lon, terminal, reg)
        return best

    def vor(self, icao, s):
        ident = struct(icao)["ident"]
        name = s.get("name", "")
        is_ils = "loc" in s
        upper = name.upper()
        if is_ils:
            vor_type = 6
        elif "VORTAC" in upper:
            vor_type = 5
        elif "TACAN" in upper:
            vor_type = 4
        elif s.get("vor"):
            vor_type = 2 if "dme" in s else 1
        else:
            vor_type = 3
        reach = s.get("range", 0)
        record = {
            "__Type": "JS_FacilityVOR", "lat": s["lat"], "lon": s["lon"], "name": name or ident, "city": "",
            "region": s["region"], "freqMHz": round(s["freq"], 2), "freqBCD16": 0, "weatherBroadcast": 0,
            "type": vor_type, "vorClass": 3 if reach >= 100 else 2 if reach >= 40 else 1, "navRange": reach * NM,
            "magneticVariation": (360 - s.get("declination", 0.0)) % 360, "trueReferenced": False,
            "dme": None, "ils": None, "tacan": None,
        }
        if "dme" in s:
            record["dme"] = {"lat": s["dme"]["lat"], "lon": s["dme"]["lon"], "alt": s["dme"]["elev"] * FT}
        if is_ils:
            gs = s.get("gs")
            category = 4 if s["loc"]["loc_only"] else 3 if "III" in upper else 2 if "II" in upper else 1
            record["ils"] = {
                "localizerCourse": s["loc"]["magnetic"], "localizerWidth": 5, "hasGlideslope": gs is not None,
                "glideslopeLat": gs["lat"] if gs else 0, "glideslopeLon": gs["lon"] if gs else 0,
                "glideslopeAlt": gs["elev"] * FT if gs else 0, "glideslopeAngle": gs["angle"] if gs else 0,
                "lsCategory": category, "hasBackcourse": False,
            }
        return with_icao(record, icao)

    def ndb(self, icao, s):
        reach = s.get("range", 0)
        record = {
            "__Type": "JS_FacilityNDB", "lat": s["lat"], "lon": s["lon"], "name": s.get("name") or struct(icao)["ident"],
            "city": "", "region": s["region"], "freqMHz": s["freq"],
            "type": 0 if reach <= 15 else 1 if reach <= 25 else 2 if reach <= 50 else 3, "range": reach * NM,
            "weatherBroadcast": 0, "bfoRequired": False,
        }
        return with_icao(record, icao)

    def intersection(self, icao):
        st = struct(icao)
        region, airport, ident = st["region"], st["airport"], st["ident"]
        point_type = "11"
        if st["type"] in ("V", "N"):
            s = self.find_navaid(st["type"], region, airport, ident)
            if not s:
                return None
            lat, lon, region = s["lat"], s["lon"], s["region"]
            point_type = "3" if st["type"] == "V" else "2"
        else:
            f = self.find_fix(region, airport, ident)
            if not f:
                return None
            lat, lon, _, region = f
        routes = []
        if not airport:
            for name, (prev, nxt, level) in sorted(self.load_airways().get((ident, region, point_type), {}).items()):
                p = self.point_icao(prev) if prev else EMPTY_ICAO
                n = self.point_icao(nxt) if nxt else EMPTY_ICAO
                routes.append({"__Type": "JS_Route", "name": name, "type": 2 if level == 2 else 1,
                               "prevIcao": p, "prevIcaoStruct": struct(p), "prevMinAlt": 0,
                               "nextIcao": n, "nextIcaoStruct": struct(n), "nextMinAlt": 0})
        return with_icao({
            "__Type": "JS_FacilityIntersection", "lat": lat, "lon": lon, "name": ident, "city": "", "region": region,
            "routes": routes, "nearestVorICAO": EMPTY_ICAO, "nearestVorICAOStruct": struct(EMPTY_ICAO),
            "nearestVorType": 0, "nearestVorFrequencyBCD16": 0, "nearestVorFrequencyMHz": 0,
            "nearestVorTrueRadial": 0, "nearestVorMagneticRadial": 0, "nearestVorDistance": 0,
        }, icao)

    # ------------------------------------------------------------------ airports and procedures
    def read_procedures(self, airport):
        if airport in self.procedures:
            return self.procedures[airport]
        records = {"SID": [], "STAR": [], "APPCH": [], "RWY": []}
        path = self.path(os.path.join("CIFP", airport + ".dat"))
        if path:
            with open(path, encoding="utf-8", errors="replace") as f:
                for line in f:
                    kind, _, rest = line.partition(":")
                    if kind in records:
                        records[kind].append(rest.rstrip().rstrip(";"))
        if len(self.procedures) > 8:
            self.procedures.pop(next(iter(self.procedures)))
        self.procedures[airport] = records
        return records

    @staticmethod
    def coordinate(text):
        text = text.strip()
        sign = -1 if text[0] in "SW" else 1
        digits = text[1:]
        degrees = len(digits) - 6
        return sign * (int(digits[:degrees]) + int(digits[degrees:degrees + 2]) / 60 +
                       int(digits[degrees + 2:]) / 100 / 3600)

    def thresholds(self, airport):
        ends = {}
        for row in self.read_procedures(airport)["RWY"]:
            head, _, tail = row.partition(";")
            a, b = head.split(","), tail.split(",")
            if len(a) < 7 or len(b) < 2:
                continue
            name = a[0].strip()[2:]
            try:
                ends[name] = {"lat": self.coordinate(b[0]), "lon": self.coordinate(b[1]),
                              "elev": float(a[3] or 0), "ls": a[5].strip(),
                              "displaced": float(b[2]) * FT if len(b) > 2 and b[2].strip().isdigit() else 0.0}
            except ValueError:
                continue
        return ends

    def runways(self, airport):
        ends = self.thresholds(airport)
        done, out = set(), []
        for name in sorted(ends):
            if name in done:
                continue
            number, side = int(name[:2]), name[2:]
            other = f"{(number + 17) % 36 + 1:02d}" + {"L": "R", "R": "L"}.get(side, side)
            a, b = ends[name], ends.get(other)
            done.update((name, other))
            if number > 18 and b:
                name, other, a, b = other, name, b, a
                number, side = int(name[:2]), name[2:]
            if b:
                pa, pb = (a["lat"], a["lon"]), (b["lat"], b["lon"])
                course = bearing(pa, pb)
                length = distance(pa, pb) + a["displaced"] + b["displaced"]
                start = project(pa, course + 180, a["displaced"])
            else:  # only one end published
                course = number * 10.0
                length = 2500.0
                start = (a["lat"], a["lon"])
            centre = project(start, course, length / 2)
            primary = f"{number:02d}"
            secondary = other[:2] if b else f"{(number + 17) % 36 + 1:02d}"
            out.append({
                "latitude": centre[0], "longitude": centre[1], "elevation": a["elev"] * FT, "direction": course,
                "designation": f"{primary}-{secondary}", "length": length, "width": 45.0, "surface": 1,
                "lighting": 3, "designatorCharPrimary": DESIGNATORS.get(side, 0),
                "designatorCharSecondary": DESIGNATORS.get(other[2:], 0), "primaryElevation": a["elev"] * FT,
                "secondaryElevation": (b or a)["elev"] * FT, "primaryThresholdLength": a["displaced"],
                "secondaryThresholdLength": b["displaced"] if b else 0.0,
                "primaryILSFrequency": self.runway_ils(airport, a["ls"]),
                "secondaryILSFrequency": self.runway_ils(airport, b["ls"] if b else ""),
            })
        return out

    def runway_ils(self, airport, ident):
        s = self.find_navaid("V", "", airport, ident) if ident else None
        if not s or "loc" not in s:
            return with_icao({"__Type": "JS_Frequency", "freqMHz": 0, "freqBCD16": 0, "type": 0, "name": "",
                              "hasGlideslope": False, "glideslopeAngle": 0, "glideslopeAlt": 0,
                              "localizerCourse": 0}, EMPTY_ICAO)
        record = self.vor(make_icao("V", s["region"], airport, ident), s)
        ils = record["ils"]
        return with_icao({"__Type": "JS_Frequency", "freqMHz": record["freqMHz"], "freqBCD16": 0, "type": 0,
                          "name": record["name"], "hasGlideslope": ils["hasGlideslope"],
                          "glideslopeAngle": ils["glideslopeAngle"], "glideslopeAlt": ils["glideslopeAlt"],
                          "localizerCourse": ils["localizerCourse"]}, record["icao"])

    @staticmethod
    def altitude(text):
        text = text.strip()
        if not text:
            return 0.0
        try:
            return (int(text[2:]) * 100 if text.startswith("FL") else int(text)) * FT
        except ValueError:
            return 0.0

    def fix_icao(self, airport, ident, region, section, subsection):
        ident, region, section, subsection = ident.strip(), region.strip(), section.strip(), subsection.strip()
        if not ident:
            return EMPTY_ICAO
        if section == "D":
            return make_icao("N" if subsection == "B" else "V", region, "", ident)
        if section == "E":
            return make_icao("W", region, "", ident)
        if section == "P":
            if subsection == "C":
                return make_icao("W", region, airport, ident)
            if subsection == "N":
                return make_icao("N", region, airport, ident)
            if subsection == "G":
                return make_icao("R", region, airport, ident)
            if subsection == "A":
                return make_icao("A", ident=ident)
            if subsection == "I":
                return make_icao("V", region, airport, ident)
        return make_icao("W", region, "", ident)

    def leg(self, airport, f):
        f = f + [""] * (34 - len(f))
        description = (f[8] + "    ")[:4]
        path = f[11].strip()
        fix = self.fix_icao(airport, f[4], f[5], f[6], f[7])
        origin = self.fix_icao(airport, f[13], f[14], f[15], f[16])
        centre = self.fix_icao(airport, f[30], f[31], f[32], f[33]) if path == "RF" else EMPTY_ICAO

        def tenth(text):
            text = text.strip().rstrip("T")
            try:
                return int(text) / 10
            except ValueError:
                return 0.0

        course_text = f[20].strip()
        length_text = f[21].strip()
        minutes = length_text.startswith("T")
        length = tenth(length_text[1:] if minutes else length_text)
        alt_desc, alt1, alt2 = f[22].strip(), self.altitude(f[23]), self.altitude(f[24])
        if not alt1 and not alt2:
            desc = 0
        elif alt_desc in ("+", "J", "H", "V"):
            desc = 2
        elif alt_desc in ("-", "Y"):
            desc = 3
        elif alt_desc == "B":
            desc = 4
        else:
            desc = 1
        speed_text = f[27].strip()
        speed = int(speed_text) if speed_text.isdigit() else 0
        speed_type = 0 if not speed else {"+": 2, "-": 3, "@": 1}.get(f[26].strip(), 3)
        try:
            angle = int(f[28].strip()) / 100
        except ValueError:
            angle = 0.0
        flags = (1 if description[3] in "ACD" else 0) | (2 if description[3] in "BI" else 0) | \
                (4 if description[3] == "M" else 0) | (8 if description[3] == "F" else 0) | \
                (16 if description[3] == "H" else 0)
        rnp_text = f[10].strip()
        rnp = 0.0
        if len(rnp_text) == 3 and rnp_text.isdigit():
            rnp = int(rnp_text[:2]) * 10 ** -int(rnp_text[2]) * NM
        record = {
            "__Type": "JS_FlightPlanLeg", "type": LEG_TYPES.get(path, 18),
            "fixIcao": fix, "fixIcaoStruct": struct(fix), "originIcao": origin, "originIcaoStruct": struct(origin),
            "arcCenterFixIcao": centre, "arcCenterFixIcaoStruct": struct(centre),
            "flyOver": description[1] in "BY", "distanceMinutes": minutes, "trueDegrees": course_text.endswith("T"),
            "distance": length if minutes else length * NM, "course": tenth(course_text), "rho": tenth(f[19]) * NM,
            "theta": tenth(f[18]), "turnDirection": {"L": 1, "R": 2}.get(f[9].strip(), 0), "altDesc": desc,
            "altitude1": alt1, "altitude2": alt2, "speedRestriction": speed, "speedRestrictionType": speed_type,
            "verticalAngle": (360 + angle) % 360 if angle else 0, "fixTypeFlags": flags, "rnp": rnp,
        }
        return record, description

    def runway_names(self, airport, transition):
        """'RW14' -> ['14']; 'RW28B' -> ['28L', '28C', '28R'] (those that exist); 'ALL' -> every runway."""
        ends = self.thresholds(airport)
        text = transition.strip()
        if text in ("", "ALL"):
            return sorted(ends)
        if not text.startswith("RW"):
            return []
        text = text[2:]
        if text.endswith("B"):
            return [n for n in sorted(ends) if n[:2] == text[:2]]
        return [text]

    def terminal_procedures(self, airport, kind):
        """SIDs or STARs grouped by procedure name."""
        out = {}
        for row in self.read_procedures(airport)[kind]:
            f = row.split(",")
            if len(f) < 12:
                continue
            route, name, transition = f[1].strip(), f[2].strip(), f[3].strip()
            proc = out.setdefault(name, {"name": name, "common": [], "enroute": {}, "runway": {}})
            leg = self.leg(airport, f)[0]
            if kind == "SID":
                part = "runway" if route in "14FT" else "enroute" if route in "36SV" else "common"
            else:
                part = "enroute" if route in "147F" else "runway" if route in "369S" else "common"
            if part == "common" and transition.startswith("RW"):
                part = "runway"
            if part == "common":
                proc["common"].append(leg)
            else:
                proc[part].setdefault(transition, []).append(leg)
        result = []
        for proc in out.values():
            runway_transitions = []
            for transition, legs in proc["runway"].items():
                for runway in self.runway_names(airport, transition):
                    runway_transitions.append({"__Type": "JS_RunwayTransition", "runwayNumber": int(runway[:2]),
                                               "runwayDesignation": DESIGNATORS.get(runway[2:], 0), "legs": legs})
            result.append({
                "__Type": "JS_Departure" if kind == "SID" else "JS_Arrival", "name": proc["name"],
                "commonLegs": proc["common"],
                "enRouteTransitions": [{"__Type": "JS_EnRouteTransition", "name": t, "legs": legs}
                                       for t, legs in proc["enroute"].items()],
                "runwayTransitions": runway_transitions,
            })
        return result

    def approaches(self, airport):
        out = {}
        for row in self.read_procedures(airport)["APPCH"]:
            f = row.split(",")
            if len(f) < 12:
                continue
            route, name, transition = f[1].strip(), f[2].strip(), f[3].strip()
            proc = out.setdefault(name, {"final": [], "missed": [], "transitions": {}, "in_missed": False,
                                         "type": name[:1]})
            leg, description = self.leg(airport, f)
            if route == "A":
                proc["transitions"].setdefault(transition, []).append(leg)
                continue
            if description[2] == "M":
                proc["in_missed"] = True
            proc["missed" if proc["in_missed"] else "final"].append(leg)
        result = []
        for name, proc in out.items():
            if not proc["final"]:
                continue
            body = name[1:]
            if not body[:2].isdigit():
                continue  # circling approaches have no runway
            number, rest = int(body[:2]), body[2:]
            designator = rest[:1] if rest[:1] in "LRC" else ""
            suffix = rest[1:] if rest[:1] in "LRC-" else rest
            suffix = suffix.strip("-")
            approach_type = APPROACH_TYPES.get(proc["type"], 0)
            result.append({
                "__Type": "JS_Approach", "name": f"{name}", "runway": f"{number:02d}{designator}",
                "approachType": approach_type, "approachSuffix": suffix, "runwayNumber": number,
                "runwayDesignator": DESIGNATORS.get(designator, 0),
                "rnavTypeFlags": 3 if approach_type == 10 and proc["type"] == "R" else 0,
                "rnpAr": proc["type"] == "H", "rnpArMissed": proc["type"] == "H",
                "transitions": [{"__Type": "JS_ApproachTransition", "name": t, "legs": legs}
                                for t, legs in proc["transitions"].items()],
                "finalLegs": proc["final"], "missedLegs": proc["missed"], "icaos": [],
            })
        return result

    def holding_patterns(self, airport):
        if self.holds is None:
            self.holds = {}
            for line in self.lines("earth_hold.dat"):
                p = line.split()
                if len(p) >= 11:
                    self.holds.setdefault(p[2], []).append(p)
        out = []
        for p in self.holds.get(airport, []):
            kind = {"11": "W", "2": "N", "3": "V"}.get(p[3], "W")
            icao = make_icao(kind, p[1], airport if kind == "W" else "", p[0])
            out.append({
                "__Type": "JS_HoldingPattern", "name": p[0], "icaoStruct": struct(icao),
                "inboundCourse": float(p[4]), "legTime": float(p[5]), "legLength": float(p[6]) * NM,
                "turnRight": p[7] == "R", "minAltitude": float(p[8]), "maxAltitude": float(p[9]),
                "speed": float(p[10]), "radius": 0, "rnp": 0,
            })
        return out

    def airport(self, ident):
        meta = self.load_airports().get(ident)
        ends = self.thresholds(ident)
        if not meta:
            if not ends:
                return None
            first = next(iter(ends.values()))
            meta = {"region": ident[:2], "lat": first["lat"], "lon": first["lon"], "elev": first["elev"],
                    "trans_alt": 0, "trans_level": 0}
        record = {
            "__Type": "JS_FacilityAirport", "name": ident, "lat": meta["lat"], "lon": meta["lon"], "city": "",
            "region": meta["region"], "airportPrivateType": 1, "fuel1": "", "fuel2": "", "bestApproach": "",
            "radarCoverage": 0, "airspaceType": 0, "airportClass": 1, "towered": True, "frequencies": [],
            "runways": self.runways(ident), "departures": self.terminal_procedures(ident, "SID"),
            "arrivals": self.terminal_procedures(ident, "STAR"), "approaches": self.approaches(ident),
            "holdingPatterns": self.holding_patterns(ident), "gates": [], "transitionAlt": meta["trans_alt"] * FT,
            "transitionLevel": meta["trans_level"] * FT, "iata": "", "loadedDataFlags": 127,
            "altitude": meta["elev"] * FT,
        }
        return with_icao(record, make_icao("A", ident=ident))

    # ------------------------------------------------------------------ requests
    def facility(self, kind, icao):
        icao = (icao + EMPTY_ICAO)[:12]
        st = struct(icao)
        if kind == "A":
            return self.airport(st["ident"])
        if kind == "W":
            return self.intersection(icao)
        s = self.find_navaid("V" if kind == "V" else "N", st["region"], st["airport"], st["ident"])
        if not s:
            return None
        return self.vor(icao, s) if kind == "V" else self.ndb(icao, s)

    def search(self, ident, filter_type, maximum):
        ident = str(ident).upper().strip()
        found = []
        if not ident:
            return found
        if filter_type in (0, 1, 8):
            airports = self.load_airports()
            if ident in airports:
                found.append(make_icao("A", ident=ident))
            elif filter_type == 1:
                found += [make_icao("A", ident=a) for a in airports if a.startswith(ident)][:maximum]
        if filter_type in (0, 2, 8):
            for lat, lon, terminal, region in self.load_fixes().get(ident, []):
                found.append(make_icao("W", region, terminal, ident))
        if filter_type in (0, 3, 4, 8, 2):
            airways = self.load_airways() if filter_type == 2 else None
            for s in self.load_navaids().get(ident, []):
                if filter_type == 3 and s["kind"] != "V" or filter_type == 4 and s["kind"] != "N":
                    continue
                if filter_type == 2 and (ident, s["region"], "3" if s["kind"] == "V" else "2") not in airways:
                    continue
                found.append(make_icao(s["kind"], s["region"], s["airport"], ident))
        return found[:maximum or 40]

    def nearest(self, search_type, lat, lon, radius, maximum):
        here = (lat, lon)
        limit = radius / 111000.0 + 0.1
        items = []

        def near(y, x):
            return abs(y - lat) <= limit and distance(here, (y, x)) <= radius

        if search_type == 1:
            for ident, a in self.load_airports().items():
                if len(ident) == 4 and near(a["lat"], a["lon"]):
                    items.append((distance(here, (a["lat"], a["lon"])), make_icao("A", ident=ident)))
        elif search_type == 2:
            for ident, entries in self.load_fixes().items():
                for y, x, terminal, region in entries:
                    if near(y, x):
                        items.append((distance(here, (y, x)), make_icao("W", region, terminal, ident)))
        elif search_type in (3, 4):
            kind = "V" if search_type == 3 else "N"
            for ident, stations in self.load_navaids().items():
                for s in stations:
                    if s["kind"] == kind and "loc" not in s and near(s["lat"], s["lon"]):
                        items.append((distance(here, (s["lat"], s["lon"])),
                                      make_icao(kind, s["region"], s["airport"], ident)))
        items.sort()
        return [icao for _, icao in items[:maximum]]


def main():
    data = NavData(sys.argv[1])
    for line in sys.stdin:
        try:
            request = json.loads(line)
        except ValueError:
            continue
        op, args = request.get("op"), request.get("args") or {}
        try:
            if op == "facility":
                result = data.facility(args.get("kind", "W"), str(args.get("icao", "")))
            elif op == "search":
                result = data.search(args.get("ident", ""), int(args.get("filter") or 0), int(args.get("max") or 40))
            elif op == "nearest":
                result = data.nearest(int(args.get("type") or 0), float(args.get("lat") or 0),
                                      float(args.get("lon") or 0), float(args.get("radius") or 0),
                                      int(args.get("max") or 40))
            else:
                result = None
        except Exception as error:  # a malformed record must not stop the service
            print(f"navdata: {op} {args}: {error!r}", file=sys.stderr)
            result = None
        sys.stdout.write(f"{int(request.get('view', 0))} {int(request.get('id', 0))} "
                         f"{json.dumps(result, separators=(',', ':'))}\n")
        sys.stdout.flush()


if __name__ == "__main__":
    main()
