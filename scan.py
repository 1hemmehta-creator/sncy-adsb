"""Stream adsb.lol daily tars (never written to disk), keep the SY tails' traces, turn them into legs.
usage: python scan.py plan.json START END outdir     (dates YYYY-MM-DD; legs kept if takeoff in [START, END])
Reads one extra day after END so legs crossing midnight close properly."""
import sys, os, io, re, csv, json, gzip, time, tarfile, datetime, traceback
import requests
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import sylegs

plan = json.load(open(sys.argv[1]))
start = datetime.date.fromisoformat(sys.argv[2]); end = datetime.date.fromisoformat(sys.argv[3])
outdir = sys.argv[4]; os.makedirs(outdir, exist_ok=True)
tails = {r['icao24']: r for r in csv.DictReader(open(os.path.join(sylegs.HERE, 'ref', os.environ.get('TAILS') or 'tails.csv'), encoding='utf-8'))}
aps = sylegs.Airports()
segs = {ic: sylegs.Segmenter() for ic in tails}
pat = re.compile(r'trace_full_([0-9a-f]{6})\.json$')
sess = requests.Session()
sess.headers['User-Agent'] = 'sncy-adsb-actions'


class Cat(io.RawIOBase):
    """One readable stream over the split parts .aa, .ab, ... in order."""
    def __init__(self, urls):
        self.urls = list(urls); self.r = None; self.n = 0
    def readable(self):
        return True
    def readinto(self, b):
        while True:
            if self.r is None:
                if not self.urls:
                    return 0
                u = self.urls.pop(0)
                time.sleep(1.0)
                self.r = sess.get(u, stream=True, timeout=120)
                self.r.raise_for_status()
            k = self.r.raw.readinto(b)
            if k:
                self.n += k
                return k
            self.r.close(); self.r = None


def read_day(day):
    ent = plan['days'].get(day)
    if not ent:
        return None, 0
    tag, parts = ent['tag'], ent['parts']
    base = os.environ.get('ADSB_BASE') or 'https://github.com/adsblol/%s/releases/download/%s/' % (ent.get('repo') or 'globe_history_' + tag[1:5], tag)
    for attempt in range(3):
        cat = Cat([base + p for p, _ in parts])
        got = {}
        try:
            with tarfile.open(fileobj=io.BufferedReader(cat, 1 << 22), mode='r|', bufsize=1 << 20) as tf:
                for m in tf:
                    mm = pat.search(m.name)
                    if mm and mm.group(1) in tails:
                        raw = tf.extractfile(m).read()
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
        log.append({'day': day, 'tag': plan['days'][day]['tag'], 'status': 'read' if d <= end else 'extra', 'bytes': nbytes,
                    'secs': round(secs, 1), 'tails_seen': len(got)})
    print(json.dumps(log[-1]), flush=True)
    d += datetime.timedelta(days=1)

lo = datetime.datetime.combine(start, datetime.time(), datetime.timezone.utc).timestamp()
hi = datetime.datetime.combine(end + datetime.timedelta(days=1), datetime.time(), datetime.timezone.utc).timestamp()
src_by_day = {k: v['tag'] for k, v in plan['days'].items()}
cols = ['icao24', 'callsign', 'dep_ts', 'arr_ts', 'points', 'origin_icao', 'origin_iata', 'dest_icao', 'dest_iata',
        'gap_flag', 'source']
with open(os.path.join(outdir, 'legs.csv'), 'w', newline='', encoding='utf-8') as f:
    w = csv.DictWriter(f, cols); w.writeheader()
    for ic, sg in segs.items():
        sg.flush()
        for leg in sg.legs:
            if not (lo <= leg['t0'] < hi):
                continue
            r = sylegs.leg_row(leg, ic, aps)
            s, e = r.pop('start'), r.pop('end')
            r['origin_iata'], r['origin_icao'] = (s[0], s[1]) if s else ('', '')
            r['dest_iata'], r['dest_icao'] = (e[0], e[1]) if e else ('', '')
            r['source'] = src_by_day.get(sylegs.fmt(leg['t0'])[:10], '')
            w.writerow(r)
with open(os.path.join(outdir, 'days.csv'), 'w', newline='', encoding='utf-8') as f:
    w = csv.DictWriter(f, ['day', 'tag', 'status', 'bytes', 'secs', 'tails_seen']); w.writeheader(); w.writerows(log)
print('chunk done', start, end, 'wall s', round(time.time() - t_all))
