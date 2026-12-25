"""Merge chunk artifacts -> data/sun_country_flights_YYYY-MM.csv (2022 schema + gap_flag), data/unresolved.csv, data/run_log.csv
usage: python merge.py ARTIFACT_DIR"""
import sys, os, csv, glob, json, datetime, collections
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import sylegs

src = sys.argv[1]
range_lo = datetime.datetime.fromisoformat(sys.argv[2] + 'T00:00:00+00:00').timestamp() if len(sys.argv) > 2 else 0
H = sylegs.HERE
tails = {r['icao24']: r for r in csv.DictReader(open(os.path.join(H, 'ref', os.environ.get('TAILS') or 'tails.csv'), encoding='utf-8'))}
ap = {}
for r in csv.DictReader(open(os.path.join(H, 'ref', 'airports_iata.csv'), encoding='utf-8')):
    ap.setdefault(r['iata'], (float(r['lat']), float(r['lon'])))
routes = {'SY': set(), 'G4': set()}
for k, fn in (('SY', 't100_routes.csv'), ('G4', 't100_routes_g4.csv')):
    for r in csv.DictReader(open(os.path.join(H, 'ref', fn), encoding='utf-8')):
        routes[k].add((int(r['year']), int(r['month']), r['origin'], r['dest']))
PREFIX = {'SY': 'SCX', 'SY_CARGO': 'SCX', 'G4': 'AAY'}
OUTNAME = {'SY': 'sun_country_flights', 'SY_CARGO': 'sun_country_cargo_flights', 'G4': 'allegiant_adsb_flights'}

legs, days = [], []
for fn in glob.glob(os.path.join(src, '**', 'legs.csv'), recursive=True):
    legs += list(csv.DictReader(open(fn, encoding='utf-8')))
for fn in glob.glob(os.path.join(src, '**', 'days.csv'), recursive=True):
    days += [r for r in csv.DictReader(open(fn, encoding='utf-8')) if r['status'] in ('read', 'no_release')]
for l in legs:
    l['dep_ts'] = float(l['dep_ts']); l['arr_ts'] = float(l['arr_ts'])

# dedupe: same aircraft, overlapping in time -> keep the longer leg (a midnight/chunk-boundary partial)
legs.sort(key=lambda l: (l['icao24'], l['dep_ts']))
kept, dups = [], 0
for l in legs:
    if kept and kept[-1]['icao24'] == l['icao24'] and l['dep_ts'] < kept[-1]['arr_ts']:
        dups += 1
        if (l['arr_ts'] - l['dep_ts']) > (kept[-1]['arr_ts'] - kept[-1]['dep_ts']):
            kept[-1] = l
        continue
    kept.append(l)

COLS = ['date_utc', 'dep_time_utc', 'arr_time_utc', 'callsign', 'origin_icao', 'origin_iata', 'dest_icao', 'dest_iata',
        'tail', 'icao24', 'faa_model', 'max_seats', 'distance_miles', 't100_sched_route_month', 'source', 'gap_flag', 'service']
bymonth, unres = collections.defaultdict(list), []
for l in kept:
    t = tails[l['icao24']]
    fl = t.get('fleet') or 'SY'
    rt = routes['G4' if fl == 'G4' else 'SY']
    dep = sylegs.fmt(l['dep_ts'])
    o, dd = l['origin_iata'], l['dest_iata']
    dist = ''
    if o and dd:
        dist = round(sylegs.hav_km(*ap[o], *ap[dd]) / 1.609344)
    y, m = int(dep[:4]), int(dep[5:7])
    row = {'date_utc': dep[:10], 'dep_time_utc': dep, 'arr_time_utc': sylegs.fmt(l['arr_ts']), 'callsign': l['callsign'],
           'origin_icao': l['origin_icao'], 'origin_iata': o, 'dest_icao': l['dest_icao'], 'dest_iata': dd,
           'tail': t['tail'], 'icao24': l['icao24'], 'faa_model': t['faa_model'], 'max_seats': t['max_seats'],
           'distance_miles': dist, 't100_sched_route_month': ('yes' if (y, m, o, dd) in rt else 'no') if (o and dd) else '',
           'source': l['source'], 'gap_flag': l['gap_flag']}
    row['service'] = 'cargo' if fl == 'SY_CARGO' else ('scheduled' if row['t100_sched_route_month'] == 'yes' else 'charter')
    why = ''
    if l['gap_flag'].startswith('start') and l['dep_ts'] - range_lo < 120:
        why = 'airborne_at_range_start'
    elif not l['callsign']:
        why = 'blank_callsign'
    elif not l['callsign'].startswith(PREFIX[fl]):
        why = 'callsign_not_' + PREFIX[fl]
    elif l['arr_ts'] - l['dep_ts'] < 180:
        why = 'under_3_min'
    elif o and o == dd:
        why = 'same_origin_dest'
    if why:
        row['reason'] = why; row['fleet'] = fl; unres.append(row)
    else:
        bymonth[(fl, dep[:7])].append(row)

os.makedirs(os.path.join(H, 'data'), exist_ok=True)
for (fl, mo), rows in sorted(bymonth.items()):
    rows.sort(key=lambda r: (r['dep_time_utc'], r['tail']))
    with open(os.path.join(H, 'data', '%s_%s.csv' % (OUTNAME[fl], mo)), 'w', newline='', encoding='utf-8') as f:
        w = csv.DictWriter(f, COLS); w.writeheader(); w.writerows(rows)
with open(os.path.join(H, 'data', 'unresolved.csv'), 'w', newline='', encoding='utf-8') as f:
    w = csv.DictWriter(f, COLS + ['reason', 'fleet']); w.writeheader(); w.writerows(sorted(unres, key=lambda r: r['dep_time_utc']))
days.sort(key=lambda r: r['day'])
with open(os.path.join(H, 'data', 'run_log.csv'), 'w', newline='', encoding='utf-8') as f:
    w = csv.DictWriter(f, ['day', 'tag', 'status', 'bytes', 'secs', 'tails_seen', 'skip', 'probes'], extrasaction='ignore'); w.writeheader(); w.writerows(days)
read = [r for r in days if r['status'] == 'read']
seen = {r['day'] for r in days}
not_scanned = []
if len(sys.argv) > 3:
    d0 = datetime.date.fromisoformat(sys.argv[2]); d1 = datetime.date.fromisoformat(sys.argv[3])
    while d0 <= d1:
        if d0.isoformat() not in seen:
            not_scanned.append(d0.isoformat())
        d0 += datetime.timedelta(days=1)
summ = {'days_not_scanned': not_scanned, 'days_read': len(read), 'days_missing': [r['day'] for r in days if r['status'] == 'no_release'],
        'legs_raw': len(legs), 'overlap_dups_dropped': dups, 'flights': sum(len(v) for v in bymonth.values()),
        'flights_by_fleet': dict(collections.Counter(k[0] for k, v in bymonth.items() for _ in v)),
        'unresolved': len(unres), 'unresolved_by_reason': dict(collections.Counter(r['reason'] for r in unres)),
        'gap_flagged_flights': sum(1 for v in bymonth.values() for r in v if r['gap_flag']),
        'mean_secs_per_day': round(sum(float(r['secs']) for r in read) / max(1, len(read)), 1),
        'mean_gb_per_day': round(sum(int(r['bytes']) for r in read) / max(1, len(read)) / 1e9, 2),
        'flights_by_month': {'%s %s' % k: len(v) for k, v in sorted(bymonth.items())}}
json.dump(summ, open(os.path.join(H, 'data', 'run_summary.json'), 'w'), indent=1)
print(json.dumps({k: v for k, v in summ.items() if k != 'flights_by_month'}))
