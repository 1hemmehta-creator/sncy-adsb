"""List adsb.lol globe_history releases (GitHub API, paginated, 1 s apart), pick one tag per day, split into chunks.
usage: python plan.py START END NCHUNKS  -> writes plan.json, prints matrix JSON to $GITHUB_OUTPUT"""
import sys, os, re, json, time, datetime
import requests

start = datetime.date.fromisoformat(sys.argv[1]); end = datetime.date.fromisoformat(sys.argv[2]); nch = int(sys.argv[3])
s = requests.Session()
s.headers.update({'Accept': 'application/vnd.github+json', 'User-Agent': 'sncy-adsb-actions'})
if os.environ.get('GITHUB_TOKEN'):
    s.headers['Authorization'] = 'Bearer ' + os.environ['GITHUB_TOKEN']
tagre = re.compile(r'^v(\d{4})\.(\d\d)\.(\d\d)-planes-readsb-(prod|staging|test)-(\d+)')
cands = {}
for yr in range(start.year, end.year + 2):
    page = 1
    while True:
        time.sleep(1.0)
        r = s.get('https://api.github.com/repos/adsblol/globe_history_%d/releases' % yr, params={'per_page': 100, 'page': page}, timeout=60)
        if r.status_code == 404:
            break
        r.raise_for_status()
        js = r.json()
        for rel in js:
            m = tagre.match(rel['tag_name'])
            if not m:
                continue
            parts = sorted((a['name'], a['size']) for a in rel.get('assets', []) if re.search(r'\.tar(\.a[a-z])?$', a['name']))
            if not parts:
                continue
            day = '%s-%s-%s' % m.group(1, 2, 3)
            cands.setdefault(day, []).append({'tag': rel['tag_name'], 'kind': m.group(4), 'parts': parts, 'repo': 'globe_history_%d' % yr,
                                              'size': sum(p[1] for p in parts)})
        if len(js) < 100:
            break
        page += 1

days = {}
d = start
while d <= end + datetime.timedelta(days=1):
    c = cands.get(d.isoformat(), [])
    prod = sorted([x for x in c if x['kind'] == 'prod'], key=lambda x: -x['size'])
    stag = sorted([x for x in c if x['kind'] != 'prod'], key=lambda x: -x['size'])  # staging, then test, by size
    pick = None
    if prod and stag and prod[0]['size'] < 0.7 * stag[0]['size']:
        pick = stag[0]          # prod is a partial day, staging is fuller
    elif prod:
        pick = prod[0]
    elif stag:
        pick = stag[0]
    if pick:
        days[d.isoformat()] = {'tag': pick['tag'], 'repo': pick['repo'], 'parts': pick['parts'], 'size': pick['size'],
                               'alts': [x['tag'] + ':%d' % x['size'] for x in c if x is not pick]}
    d += datetime.timedelta(days=1)

# FORCE=day:tag,day:tag picks a named release for a day (a prod file with an outage window; 29 Dec 2026)
for fx in (x for x in os.environ.get('FORCE', '').split(',') if x):
    fd, ft = fx.split(':')
    hit = [x for x in cands.get(fd, []) if x['tag'] == ft]
    if hit:
        days[fd] = {'tag': ft, 'repo': hit[0]['repo'], 'parts': hit[0]['parts'], 'size': hit[0]['size'], 'alts': ['forced']}
    print('force', fd, ft, 'found' if hit else 'NOT FOUND')
ndays = (end - start).days + 1
chunks = []
for i in range(nch):
    a = start + datetime.timedelta(days=ndays * i // nch)
    b = start + datetime.timedelta(days=ndays * (i + 1) // nch - 1)
    if b >= a and not os.environ.get('RANGES'):
        chunks.append({'id': '%02d' % i, 'start': a.isoformat(), 'end': b.isoformat()})
for i, rg in enumerate(x for x in os.environ.get('RANGES', '').split(',') if x):
    a, b = rg.split(':')
    chunks.append({'id': 'r%02d' % i, 'start': a, 'end': b})
json.dump({'start': start.isoformat(), 'end': end.isoformat(), 'days': days, 'chunks': chunks}, open('plan.json', 'w'), indent=0)
print('days with release', sum(1 for k in days if k <= end.isoformat()), 'of', ndays, 'chunks', len(chunks))
if os.environ.get('GITHUB_OUTPUT'):
    with open(os.environ['GITHUB_OUTPUT'], 'a') as f:
        f.write('matrix=' + json.dumps({'include': chunks}) + '\n')
