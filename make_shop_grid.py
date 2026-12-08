"""건물 자료(raw/seoul_gu/*.json) → 용도별 연면적 50m 격자
  shop   : 근린생활·판매·위락·숙박 → shop_grid.json.gz
  office : 업무시설                → office_grid.json.gz
형식: {"o":[lon0,lat0], "kx":.., "ky":.., "c":50, "g":[[ix,iy,m2],...]}  (격자 좌표 = ((lon-lon0)*kx//c, (lat-lat0)*ky//c))
사용: python make_shop_grid.py <건물 json 폴더> shop_grid.json.gz [shop|office]
"""
import sys, json, glob, gzip, math, collections, os
USES = {'shop': {'제1종근린생활시설', '제2종근린생활시설', '근린생활시설', '판매시설', '위락시설', '숙박시설'},
        'office': {'업무시설'}}
LON0, LAT0, C = 126.76, 37.41, 50.0
KX, KY = 111320 * math.cos(math.radians(37.55)), 110540.0
kind = sys.argv[3] if len(sys.argv) > 3 else 'shop'
want = USES[kind]
g = collections.defaultdict(float)
for f in glob.glob(os.path.join(sys.argv[1], '*.json')):
    for ft in json.load(open(f, encoding='utf-8'))['features']:
        p = ft['properties']; geo = ft['geometry']
        if p.get('use_nm') not in want or not geo or not geo['coordinates'] or not geo['coordinates'][0]:
            continue
        ring = geo['coordinates'][0][0] if geo['type'] == 'MultiPolygon' else geo['coordinates'][0]
        xs = [(c[0] - LON0) * KX for c in ring]; ys = [(c[1] - LAT0) * KY for c in ring]
        if len(xs) < 3:
            continue
        a = 0.5 * abs(sum(xs[i] * ys[i - 1] - xs[i - 1] * ys[i] for i in range(len(xs))))
        cx, cy = sum(xs) / len(xs), sum(ys) / len(ys)
        g[(int(cx // C), int(cy // C))] += a * max(1, p.get('floors') or 1)
out = {'o': [LON0, LAT0], 'kx': KX, 'ky': KY, 'c': C, 'src': '건축물 GIS(용도·층수) — %s 연면적' % kind,
       'g': [[k[0], k[1], round(v)] for k, v in g.items() if v >= 1]}
with gzip.open(sys.argv[2], 'wt', encoding='utf-8') as f:
    json.dump(out, f, separators=(',', ':'))
print('%s 격자 %d칸, 연면적 합 %.1f km²' % (kind, len(out['g']), sum(v for _, _, v in out['g']) / 1e6))
