"""지하철역 승하차 → 보행자 시뮬레이션 출발·도착 (12/4)

지도 index.html 의 지하철 승하차 레이어(subLoad/subFlow)와 같은 방법으로 역을 만듦:
  - 역 위치: 서울 열린데이터 subwayStationMaster (중계 서버 /api/seoul?d=station)
  - 시간대 승하차: 월 평균(subway_hour.json, 교통카드) — 1~8호선은 같은 요일 종류(평일·토·일) 최근 실측(/api/subway-day)으로 덮어씀
  - 출구: subway_exits.json(OpenStreetMap 2,121곳) 을 가장 가까운 역(350m 안)에 붙임
결과 subway_<HH>.json = {'hh','ymd','type','ym','st':[{nm,lon,lat,on,off,live,ex:[[lon,lat],...]}]}
  on = 그 시간 타는 사람(역으로 걸어 들어옴), off = 내리는 사람(역에서 걸어 나감)

사용: python ped_subway.py --at "YYYY-MM-DD HH:00" --out subway_HH.json
      (시험) --station-file --hour-file --day-file --exits-file 로 받아 둔 파일 사용
"""
import os, sys, re, json, math, argparse, datetime
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import sim_auto as A

SUB_ALIAS = {'자양': '뚝섬유원지', '당고개': '불암산'}
PAGES = 'https://jinwonchoi-alt.github.io/seoul3d-sim'
SITE = 'https://seoul3d.jinwonchoi.workers.dev'


def norm(n):
    k = re.sub(r'\(.*?\)', '', str(n or '')); k = re.sub(r'역$', '', k).strip()
    return SUB_ALIAS.get(k, k)


def line_key(x):
    k = re.sub(r'\s', '', str(x or '')); k = re.sub(r'\(.*?\)', '', k); k = re.sub(r'2~3단계$', '', k)
    return '경의중앙선' if k == '경의선' else k


def line_eq(a, b):
    a, b = line_key(a), line_key(b)
    return a == b or {a, b} == {'중앙선', '경의중앙선'}


def dist(c, s):
    return math.hypot((c[0] - s['lon']) * 111320 * math.cos(math.radians(s['lat'])), (c[1] - s['lat']) * 110540)


def build(station_rows, hour, day, exits, hh):
    pos = {}
    for r in station_rows:
        try:
            lat, lon = float(r['LAT']), float(r['LOT'])
        except Exception:
            continue
        if not (lat > 33 and lon > 124):
            continue
        pos.setdefault(norm(r['BLDN_NM']), []).append((lon, lat, r['ROUTE']))
    st = {}
    for r in hour.get('rows', []):
        nm = norm(r[0]); P = pos.get(nm)
        if not P:
            continue
        same = [p for p in P if line_eq(p[2], r[1])]
        use = same or P
        if not same and len(P) > 1 and any(dist((p[0], p[1]), {'lon': P[0][0], 'lat': P[0][1]}) > 1000 for p in P):
            continue
        lon = sum(p[0] for p in use) / len(use); lat = sum(p[1] for p in use) / len(use)
        cand = st.setdefault(nm, [])
        s = next((x for x in cand if dist((lon, lat), x) < 500), None)
        if not s:
            s = {'nm': nm, 'lon': lon, 'lat': lat, 'by': {}}; cand.append(s)
        L = s['by'].setdefault(r[1], {'on': [0] * 24, 'off': [0] * 24})
        for h in range(24):
            L['on'][h] += r[2][h] or 0; L['off'][h] += r[3][h] or 0
    sts = [s for v in st.values() for s in v]
    dmap = {}
    for r in (day or {}).get('rows', []):
        dmap[norm(r[0]) + '|' + r[1]] = (float(r[2] or 0), float(r[3] or 0))
    out = []
    for s in sts:
        on = off = 0.0; live = False
        for line, L in s['by'].items():
            v = dmap.get(s['nm'] + '|' + line)
            if v:
                on += v[0]; off += v[1]; live = True
            else:
                on += L['on'][hh]; off += L['off'][hh]
        out.append({'nm': s['nm'], 'lon': round(s['lon'], 6), 'lat': round(s['lat'], 6), 'on': round(on), 'off': round(off), 'live': live, 'ex': []})
    for e in exits or []:
        p = (e[0] / 1e5, e[1] / 1e5); best, bd = None, 350
        for s in out:
            if abs(s['lat'] - p[1]) > 0.004 or abs(s['lon'] - p[0]) > 0.005:
                continue
            d = dist(p, s)
            if d < bd:
                bd, best = d, s
        if best:
            best['ex'].append([round(p[0], 6), round(p[1], 6)])
    return out


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument('--at', default=None)
    ap.add_argument('--api', default=A.API_DEFAULT)
    ap.add_argument('--out', required=True)
    ap.add_argument('--station-file'); ap.add_argument('--hour-file'); ap.add_argument('--day-file'); ap.add_argument('--exits-file')
    a = ap.parse_args()
    at = datetime.datetime.strptime(a.at, '%Y-%m-%d %H:%M') if a.at else datetime.datetime.utcnow() + datetime.timedelta(hours=9)
    hh = at.hour
    ld = lambda f: json.load(open(f, encoding='utf-8'))
    station = ld(a.station_file) if a.station_file else A.get_json(a.api + '/api/seoul?d=station')
    if a.hour_file:
        hour = ld(a.hour_file)
    else:
        try:
            hour = A.get_json(PAGES + '/subway_hour.json')
        except Exception:
            hour = A.get_json(a.api + '/api/subway-hour')
    day = None
    if a.day_file:
        day = ld(a.day_file)
    else:
        try:
            day = A.get_json('%s/api/subway-day?ymd=%s&hh=%02d' % (a.api, at.strftime('%Y%m%d'), hh))
            if not day.get('rows'):
                day = None
        except Exception as e:
            print('1~8호선 일별 실측 못 받음 (월 평균만 씀):', e)
    exits = ld(a.exits_file) if a.exits_file else A.get_json(SITE + '/subway_exits.json')
    st = build(station.get('rows', []), hour, day, exits, hh)
    json.dump({'hh': '%02d' % hh, 'ymd': (day or {}).get('ymd'), 'type': (day or {}).get('type'), 'ym': hour.get('ym'), 'st': st},
              open(a.out, 'w', encoding='utf-8'), ensure_ascii=False)
    print('지하철 %02d시: 역 %d곳, 승차 %d · 하차 %d (시간당), 1~8호선 실측 반영 %d곳, 출구 %d곳 → %s' % (
        hh, len(st), sum(s['on'] for s in st), sum(s['off'] for s in st), sum(1 for s in st if s['live']), sum(len(s['ex']) for s in st), a.out))


if __name__ == '__main__':
    main()
