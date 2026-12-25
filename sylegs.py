"""Turn readsb trace points into flight legs. Every leg comes from trace points; airports are matched, never invented."""
import csv, math, os, datetime

HERE = os.path.dirname(os.path.abspath(__file__))
GAP_SPLIT_LOW = 1200      # s: only gaps longer than this can end a leg (then by SLOW_KT)
GAP_SPLIT_ANY = 4 * 3600  # s: a gap this long always ends the leg
MIDAIR_AGL = 4000         # first/last airborne point above this (ft above field) with no ground point = tracking gap
SLOW_KT = 220            # kt: implied speed across a gap below this = it was on the ground in the gap
GROUND_LINK = 900         # s: a ground point this close to takeoff/landing anchors the airport


def hav_km(a, b, c, d):
    p = math.pi / 180
    x = math.sin((c - a) * p / 2) ** 2 + math.cos(a * p) * math.cos(c * p) * math.sin((d - b) * p / 2) ** 2
    return 2 * 6371.0088 * math.asin(math.sqrt(x))


class Airports:
    def __init__(self, fn=os.path.join(HERE, 'ref', 'airports_iata.csv')):
        self.rows = []
        for r in csv.DictReader(open(fn, encoding='utf-8')):
            self.rows.append((r['iata'], r['icao'], r['type'], r['scheduled'] == 'yes', float(r['lat']), float(r['lon']),
                              float(r['elev_ft']) if r['elev_ft'] else 0.0))
        self.grid = {}
        for a in self.rows:
            self.grid.setdefault((int(a[4] // 1), int(a[5] // 1)), []).append(a)

    def near(self, lat, lon):
        out = []
        gi, gj = int(lat // 1), int(lon // 1)
        for i in (gi - 1, gi, gi + 1):
            for j in (gj - 1, gj, gj + 1):
                for a in self.grid.get((i, j), []):
                    out.append((hav_km(lat, lon, a[4], a[5]), a))
        out.sort(key=lambda x: x[0])
        return out

    def match(self, lat, lon):
        """On-field (<3 km) any IATA airport; else large/medium scheduled within 15 km; else any IATA within 10 km."""
        c = self.near(lat, lon)
        if c and c[0][0] <= 3:
            return c[0][1], c[0][0]
        for d, a in c:
            if d <= 15 and a[2] in 'LM' and a[3]:
                return a, d
        for d, a in c:
            if d <= 10:
                return a, d
        return None, None


def match_air(aps, lat, lon, alt):
    """Airborne endpoint with no ground point. Only below MIDAIR_AGL above the field. On-field (<3 km) any IATA;
    else large/medium scheduled within 10 km + 5 km per 1000 ft above field (a 3-degree approach/climb path, max 30 km);
    else any IATA within 10 km."""
    c = [(d, a) for d, a in aps.near(lat, lon) if alt - a[6] <= MIDAIR_AGL]
    if c and c[0][0] <= 3:
        return c[0][1]
    for d, a in c:
        if a[2] in 'LM' and a[3] and d <= 10 + 5 * max(0.0, alt - a[6]) / 1000:
            return a
    for d, a in c:
        if d <= 10:
            return a
    return None


class Segmenter:
    """Feed one aircraft's points in time order (across days); collects legs."""
    def __init__(self):
        self.cur = None
        self.last_ground = None   # (ts, lat, lon)
        self.last_ts = None
        self.legs = []

    def _close(self, landed_pt=None):
        c = self.cur
        if c is None:
            return
        c['land_ground'] = landed_pt
        self.legs.append(c)
        self.cur = None

    def feed(self, ts, lat, lon, alt, gs, cs):
        if lat is None or lon is None or alt is None:
            return
        # 'ground' at over 250 kt is a bad air/ground bit mid-flight, not a landing
        ground = (alt == 'ground' and not (gs is not None and gs > 250)) or \
                 (isinstance(alt, (int, float)) and gs is not None and gs < 50)
        if alt == 'ground' and not ground:
            return
        c = self.cur
        if c is not None:
            gap = ts - c['t1']
            if ground:
                self._close((ts, lat, lon))
            elif gap > GAP_SPLIT_LOW:
                kt = hav_km(c['lat1'], c['lon1'], lat, lon) / gap * 3600 / 1.852
                # long gap: a new leg only if the aircraft covered the gap far slower than it flies
                # (it landed and turned unseen); a flight that just crossed a coverage hole stays one leg
                if gap > GAP_SPLIT_ANY or kt < SLOW_KT:
                    self._close(None)
        if ground:
            self.last_ground = (ts, lat, lon)
            self.last_ts = ts
            return
        if self.cur is None:
            lg = self.last_ground if (self.last_ground and ts - self.last_ground[0] <= GROUND_LINK) else None
            self.cur = {'t0': ts, 'lat0': lat, 'lon0': lon, 'a0': alt, 'dep_ground': lg, 'cs': {},
                        't1': ts, 'lat1': lat, 'lon1': lon, 'a1': alt, 'n': 0}
            self.last_ground = None
        c = self.cur
        c['t1'], c['lat1'], c['lon1'], c['a1'] = ts, lat, lon, alt
        c['n'] += 1
        if cs:
            c['cs'][cs] = c['cs'].get(cs, 0) + 1
        self.last_ts = ts

    def flush(self):
        self._close(None)


def trace_points(d):
    """Yield (ts, lat, lon, alt, gs, callsign) from a readsb trace_full json dict."""
    t0 = d['timestamp']
    for p in d['trace']:
        det = p[8] if len(p) > 8 and isinstance(p[8], dict) else None
        cs = (det.get('flight') or '').strip() if det else ''
        yield t0 + p[0], p[1], p[2], p[3], p[4], cs


def fmt(ts):
    return datetime.datetime.fromtimestamp(ts, datetime.timezone.utc).strftime('%Y-%m-%d %H:%M:%S')


def leg_row(leg, icao, aps):
    """Resolve airports and flags. Returns dict (raw leg fields + airports + flags)."""
    cs = max(leg['cs'].items(), key=lambda x: x[1])[0] if leg['cs'] else ''
    out = {'icao24': icao, 'callsign': cs, 'dep_ts': leg['t0'], 'arr_ts': leg['t1'], 'points': leg['n']}
    flags = []
    for side, gkey, la, lo, alt in (('start', 'dep_ground', leg['lat0'], leg['lon0'], leg['a0']),
                                    ('end', 'land_ground', leg['lat1'], leg['lon1'], leg['a1'])):
        g = leg[gkey]
        if g is not None:
            ap, dist = aps.match(g[1], g[2])
            ok = ap is not None
        else:
            ap = match_air(aps, la, lo, alt)
            ok = ap is not None
        if not ok:
            nb = [x for x in aps.near(la, lo) if x[0] <= 100]
            flags.append('%s nearest=%s %dkm %dft' % (side, nb[0][1][0], round(nb[0][0]), alt) if nb else '%s nearest=none %dft' % (side, alt))
        out[side] = ap
    out['gap_flag'] = '; '.join(flags)
    return out
