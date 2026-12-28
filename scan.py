"""Stream adsb.lol daily tars (never written to disk), keep the SY tails' traces, turn them into legs.
usage: python scan.py plan.json START END outdir     (dates YYYY-MM-DD; legs kept if takeoff in [START, END])
Reads one extra day after END so legs crossing midnight close properly."""
import sys, os, io, re, csv, json, gzip, zlib, time, tarfile, datetime, traceback
import requests
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import sylegs

plan = json.load(open(sys.argv[1]))
start = datetime.date.fromisoformat(sys.argv[2]); end = datetime.date.fromisoformat(sys.argv[3])
outdir = sys.argv[4]; os.makedirs(outdir, exist_ok=True)
tails = {r['icao24']: r for r in csv.DictReader(open(os.path.join(sylegs.HERE, 'ref', os.environ.get('TAILS') or 'tails.csv'), encoding='utf-8'))}
aps = sylegs.Airports()
import collections
segs = collections.defaultdict(sylegs.Segmenter)
WIDE = os.environ.get('WIDE_CS') == 'yes'
pat = re.compile(r'trace_full_([0-9a-f]{6})\.json$')
sess = requests.Session()
sess.headers['User-Agent'] = 'sncy-adsb-actions'


class Cat(io.RawIOBase):
    """One readable stream over the split parts .aa, .ab, ... in order. Items are url or (url, first_byte)."""
    def __init__(self, urls):
        self.urls = [u if isinstance(u, tuple) else (u, 0) for u in urls]; self.r = None; self.n = 0
    def readable(self):
        return True
    def readinto(self, b):
        while True:
            if self.r is None:
                if not self.urls:
                    return 0
                u, off = self.urls.pop(0)
                time.sleep(1.0)
                self.r = sess.get(u, stream=True, timeout=120, headers={'Range': 'bytes=%d-' % off} if off else {})
                self.r.raise_for_status()
                if off and self.r.status_code != 206:
                    raise IOError('range not honoured')
            k = self.r.raw.readinto(b)
            if k:
                self.n += k
                return k
            self.r.close(); self.r = None


WIN = 256 * 1024
probes = [0]


def rng(urls, sizes, off, n):
    """Bytes [off, off+n) of the logical concatenation of the parts."""
    out = b''; acc = 0
    for u, sz in zip(urls, sizes):
        lo, hi = max(off, acc), min(off + n, acc + sz)
        if lo < hi:
            time.sleep(0.25); probes[0] += 1   # small sequential range probes
            r = sess.get(u, headers={'Range': 'bytes=%d-%d' % (lo - acc, hi - acc - 1)}, timeout=60)
            if r.status_code != 206:
                raise IOError('range not honoured')
            out += r.content
        acc += sz
    return out


def headers_in(b, base):
    """Valid ustar headers (checksum checked) at 512-aligned offsets of a window that starts 512-aligned."""
    for i in range(0, len(b) - 511, 512):
        h = b[i:i + 512]
        if h[257:262] != b'ustar':
            continue
        try:
            ck = int(h[148:156].split(b'\0')[0].strip() or b'0', 8)
        except ValueError:
            continue
        if ck != sum(h[:148]) + 256 + sum(h[156:]):
            continue
        nm = (h[345:500].split(b'\0')[0] + b'/' + h[:100].split(b'\0')[0]).decode('latin1')
        yield base + i, nm


def first_traces(urls, sizes, guess):
    """Offset of the first tar header under traces/, or None. Layout is acas, heatmap (few big members), traces
    (many small members). Binary search on 256 KB windows; a window with no header is inside a big member, so it
    lies before traces."""
    total = sum(sizes)
    def cls(off):
        off -= off % 512
        for k in range(2):
            for o, nm in headers_in(rng(urls, sizes, off + k * WIN, WIN), off + k * WIN):
                return o, '/traces/' in '/' + nm.lstrip('./')
        return None, False
    lo, hi, cand = 0, total, None
    if guess:
        for o in (guess - 32 * 2 ** 20, guess + 32 * 2 ** 20):
            if 0 < o < total:
                h, t = cls(o)
                if h is None or not t:
                    lo = max(lo, (h + 512) if h is not None else o)
                elif h < hi:
                    hi, cand = h, h
    while hi - lo > WIN:
        mid = (lo + hi) // 2; mid -= mid % 512
        h, t = cls(mid)
        if h is None:
            lo = mid
        elif h >= hi:
            hi = mid          # no header in [mid, hi)
        elif t:
            hi, cand = h, h
        else:
            lo = h + 512
    lo -= lo % 512
    for o, nm in headers_in(rng(urls, sizes, lo, hi - lo + 512), lo):
        if '/traces/' in '/' + nm.lstrip('./'):
            return o
    return cand


last_off = [0]


def read_day(day):
    ent = plan['days'].get(day)
    if not ent:
        return None, 0
    tag, parts = ent['tag'], ent['parts']
    base = os.environ.get('ADSB_BASE') or 'https://github.com/adsblol/%s/releases/download/%s/' % (ent.get('repo') or 'globe_history_' + tag[1:5], tag)
    for attempt in range(3):
        urls = [base + p for p, _ in parts]; sizes = [sz for _, sz in parts]
        start = 0
        if os.environ.get('SKIP') == 'yes':
            try:
                start = first_traces(urls, sizes, last_off[0]) or 0
            except Exception:
                traceback.print_exc(); start = 0
            last_off[0] = start
        if start:
            acc, items = 0, []
            for u, sz in zip(urls, sizes):
                if start < acc + sz:
                    items.append((u, max(0, start - acc)))
                acc += sz
            cat = Cat(items)
        else:
            cat = Cat(urls)
        got = {}
        try:
            with tarfile.open(fileobj=io.BufferedReader(cat, 1 << 22), mode='r|', bufsize=1 << 20) as tf:
                for m in tf:
                    mm = pat.search(m.name)
                    if mm and (WIDE or mm.group(1) in tails):
                        raw = tf.extractfile(m).read()
                        if mm.group(1) not in tails:
                            # byte prefilter: inflate only the first 64 KB and look for an SCX callsign there
                            try:
                                head = zlib.decompressobj(31).decompress(raw, 65536) if raw[:2] == b'\x1f\x8b' else raw[:65536]
                            except zlib.error:
                                head = raw[:65536]
                            if b'"SCX' not in head:
                                continue
                        try:
                            raw = gzip.decompress(raw)
                        except OSError:
                            pass
                        got[mm.group(1)] = json.loads(raw)
            return got, cat.n
        except Exception:
            traceback.print_exc()
            time.sleep(30 * (attempt + 1))
    raise SystemExit('day %s failed 3 times' % day)


log = []
d = start
t_all = time.time()
while d <= end + datetime.timedelta(days=1):
    day = d.isoformat()
    if os.path.exists(os.path.join(sylegs.HERE, 'STOP')):
        raise SystemExit('STOP')
    t = time.time()
    got, nbytes = read_day(day)
    secs = time.time() - t
    if got is None:
        log.append({'day': day, 'tag': '', 'status': 'no_release' if d <= end else 'extra_missing', 'bytes': 0, 'secs': 0, 'tails_seen': 0})
    else:
        for ic in sorted(got):
            for pt in sylegs.trace_points(got[ic]):
                segs[ic].feed(*pt)
        log.append({'day': day, 'tag': plan['days'][day]['tag'], 'status': 'read' if d <= end else 'extra', 'bytes': nbytes, 'skip': last_off[0], 'probes': probes[0],
                    'secs': round(secs, 1), 'tails_seen': len(got)})
    print(json.dumps(log[-1]), flush=True)
    d += datetime.timedelta(days=1)

lo = datetime.datetime.combine(start, datetime.time(), datetime.timezone.utc).timestamp()
hi = datetime.datetime.combine(end + datetime.timedelta(days=1), datetime.time(), datetime.timezone.utc).timestamp()
src_by_day = {k: v['tag'] for k, v in plan['days'].items()}
cols = ['icao24', 'callsign', 'dep_ts', 'arr_ts', 'points', 'origin_icao', 'origin_iata', 'dest_icao', 'dest_iata',
        'gap_flag', 'source', 'lat0', 'lon0', 'alt0', 'lat1', 'lon1', 'alt1', 'kept_by']
with open(os.path.join(outdir, 'legs.csv'), 'w', newline='', encoding='utf-8') as f:
    w = csv.DictWriter(f, cols); w.writeheader()
    for ic, sg in segs.items():
        sg.flush()
        for leg in sg.legs:
            if not (lo <= leg['t0'] < hi):
                continue
            r = sylegs.leg_row(leg, ic, aps)
            r.update(lat0=round(leg['lat0'], 4), lon0=round(leg['lon0'], 4), alt0=leg['a0'], lat1=round(leg['lat1'], 4), lon1=round(leg['lon1'], 4), alt1=leg['a1'], kept_by='tail' if ic in tails else 'callsign_SCX')
            s, e = r.pop('start'), r.pop('end')
            r['origin_iata'], r['origin_icao'] = (s[0], s[1]) if s else ('', '')
            r['dest_iata'], r['dest_icao'] = (e[0], e[1]) if e else ('', '')
            r['source'] = src_by_day.get(sylegs.fmt(leg['t0'])[:10], '')
            w.writerow(r)
with open(os.path.join(outdir, 'days.csv'), 'w', newline='', encoding='utf-8') as f:
    w = csv.DictWriter(f, ['day', 'tag', 'status', 'bytes', 'secs', 'tails_seen', 'skip', 'probes'], extrasaction='ignore'); w.writeheader(); w.writerows(log)
print('chunk done', start, end, 'wall s', round(time.time() - t_all))
