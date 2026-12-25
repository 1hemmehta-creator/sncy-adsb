"""Unit test: N836SY (ab704b) on 15 Jul 2024 must give the 5 known legs."""
import sys, os, json, gzip
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import sylegs
b = open(sys.argv[1], 'rb').read()
try: b = gzip.decompress(b)
except OSError: pass
d = json.loads(b)
sg = sylegs.Segmenter(); aps = sylegs.Airports()
for p in sylegs.trace_points(d): sg.feed(*p)
sg.flush()
got = []
for l in sg.legs:
    r = sylegs.leg_row(l, 'ab704b', aps)
    got.append((r['callsign'], r['start'][0] if r['start'] else '', r['end'][0] if r['end'] else ''))
    print(r['callsign'], sylegs.fmt(r['dep_ts']), sylegs.fmt(r['arr_ts']), got[-1][1], got[-1][2], 'flag=' + r['gap_flag'], r['points'])
want = [('SCX1494', 'CMH', 'MSP'), ('SCX9021', 'MSP', 'OMA'), ('SCX608', 'OMA', 'MSP'), ('SCX649', 'MSP', 'DEN'), ('SCX650', 'DEN', 'MSP')]
assert got == want, got
print('UNIT TEST PASS')
