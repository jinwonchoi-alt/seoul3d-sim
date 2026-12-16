"""보행자 시뮬레이션 (12/4 시범) — 서울시 도보 네트워크 + 행정동별 생활인구(+ 실시간 인구) → SUMO 보행자 → 지도용 파일

사용:
  python ped_sim.py <구코드> --ped-net ped_<구>.net.xml.gz --dong seoul_dong.json --spop-dir <spop_*.json.gz 폴더>
                    [--ppl-file ppl_all.json --hotspots hotspots.json] [--at "YYYY-MM-DD HH:00"] --out ped/<구>.json
수요 만드는 법:
  1) 그 시각과 같은 요일·시간의 생활인구(서울시·KT, 행정동별, 가장 최근 자료)를 동마다 가져옴
  2) 동 인구 × 걷는 비율(WALK_SHARE) = 그 동에서 '지금 걷고 있는 사람 수' → 평균 걷는 시간으로 나눠 출발 수를 정함
  3) 출발·도착은 그 동 안의 보행 길 끝점에서 고름(지하철 통로·횡단보도 근처는 더 자주), 거리 200m~1.2km
  4) 실시간 인구(주요 121곳)가 평소보다 많으면 그 구역 안 출발을 그만큼 늘림
  출처: 서울특별시·KT 서울시 통신데이터(생활인구), 서울시 도보 네트워크 공간정보, 통계청 SGIS 행정동 경계(vuski/admdongkor)
"""
import os, sys, json, gzip, glob, math, random, argparse, datetime, subprocess, collections
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import sim_auto as A

WALK_SHARE = 0.012     # 그 동에 있는 사람 중 지금 길을 걷는 비율 (1.2%) — S-DoT·조사자료로 나중에 맞춤
TRIP_MIN, TRIP_MAX = 200.0, 1200.0   # 한 번 걷는 거리(m)
WALK_SPEED = 1.25       # m/s (평균 걷는 시간 계산용)
SUB_MIN, SUB_MAX = 150.0, 900.0     # 지하철 출구에서 걷는 거리(m)
# 12/16: 시간대별 걷는 비율 보정 (S-DoT 실측÷시뮬레이션, 12/14 18시~12/16 08시 23회 운영 결과로 계산, 날짜 빼기 검증: 중앙값 0.38→1.01)
# --hour-adj 를 주면 share·sub_scale 에 그 시각 배수를 곱함
HOUR_F = {'00': 0.163, '01': 0.123, '02': 0.092, '03': 0.078, '04': 0.092, '05': 0.129, '06': 0.172, '07': 0.248, '08': 0.379, '09': 0.528, '10': 0.53, '11': 0.532,
          '12': 0.68, '13': 0.87, '14': 0.738, '15': 0.626, '16': 0.561, '17': 0.502, '18': 0.618, '19': 0.741, '20': 0.58, '21': 0.489, '22': 0.412, '23': 0.259}


def tool(name):
    return A.tool(A.sumo_home(), name)


def kst_now():
    return datetime.datetime.utcnow() + datetime.timedelta(hours=9)


def load_spop(spop_dir, at):
    """at 과 같은 요일·시간의 가장 최근 생활인구 {동코드: 인구}"""
    files = sorted(glob.glob(os.path.join(spop_dir, 'spop_*.json.gz')), reverse=True)
    want_wd, hh = at.weekday(), '%02d' % at.hour
    pick = None
    for f in files:
        d = datetime.datetime.strptime(os.path.basename(f)[5:13], '%Y%m%d')
        if d.weekday() == want_wd:
            pick = f; break
    if not pick and files:
        pick = files[0]
    if not pick:
        return {}, None
    pop = {}
    for r in json.load(gzip.open(pick)):
        if r['h'] == hh:
            pop[r['dong'].strip()] = r['p']
    return pop, os.path.basename(pick)[5:13]


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument('gu')
    ap.add_argument('--ped-net', required=True)
    ap.add_argument('--dong', required=True)
    ap.add_argument('--spop-dir', required=True)
    ap.add_argument('--ppl-file', default=None)
    ap.add_argument('--hotspots', default=None)
    ap.add_argument('--at', default=None, help='시각 "YYYY-MM-DD HH:00" (기본: 지금)')
    ap.add_argument('--subway', default=None, help='ped_subway.py 결과(역별 그 시간 승하차·출구) — 출구에서 나오고 들어가는 사람')
    ap.add_argument('--markets', default=None, help='markets.json (전통시장 위치·점포수) — 시장 근처 길은 사람이 몰리게 가중치')
    ap.add_argument('--sdot-w', default=None, help='sdot_w.json — S-DoT 센서별 보정계수 [lon,lat,f]: 센서 150m 안 길 가중치에 곱함 (검증용 센서 c%%10<3 은 뺌)')
    ap.add_argument('--shop-grid', default=None, help='shop_grid.json.gz — 상가 연면적 50m 격자: 노드 200m 안 상가 연면적으로 출발·도착 가중치 (서울 어디나 같은 규칙)')
    ap.add_argument('--shop-beta', type=float, default=0.8, help='상가 가중치 지수: (1 + 200m 안 상가 연면적/1000㎡) ** beta')
    ap.add_argument('--shop-cap', type=float, default=20.0)
    ap.add_argument('--office-grid', default=None, help='office_grid.json.gz — 업무시설 연면적 50m 격자: 노드 400m 안 업무 연면적으로 가중치 (12/8)')
    ap.add_argument('--office-beta', type=float, default=0.9)
    ap.add_argument('--sub-scale', type=float, default=1.0, help='지하철 승하차 중 출구에서 걸어 나가·들어오는 사람으로 넣는 비율 (12/8: 1.0 이면 경로의 50~65%%가 지하철이라 출구 주변 과대)')
    ap.add_argument('--fc', action='store_true', help='예측 시뮬레이션 (결과에 fc=시각을 넣어 sim/fc 목록에 들어가게 함)')
    ap.add_argument('--minutes', type=int, default=10)
    ap.add_argument('--warmup', type=int, default=8)
    ap.add_argument('--share', type=float, default=WALK_SHARE)
    ap.add_argument('--hour-adj', action='store_true', help='시간대별 걷는 비율 보정 (HOUR_F, 12/16)')
    ap.add_argument('--fcd-dt', type=int, default=5)
    ap.add_argument('--seed', type=int, default=7)
    ap.add_argument('--work', default='work_ped')
    ap.add_argument('--out', required=True)
    a = ap.parse_args()
    random.seed(a.seed)
    at = datetime.datetime.strptime(a.at, '%Y-%m-%d %H:%M') if a.at else kst_now()
    hour_f = HOUR_F['%02d' % at.hour] if a.hour_adj else None
    if hour_f:
        a.share *= hour_f; a.sub_scale *= hour_f
    from shapely.geometry import shape, Point
    from shapely.prepared import prep
    sumolib = A.sumolib_of(A.sumo_home())
    net = sumolib.net.readNet(a.ped_net)
    # 동 경계 (이 구 + 바로 옆 동까지는 도로망에 들어 있을 수 있음)
    dongs = [(f['properties']['cd'], f['properties']['nm'], shape(f['geometry'])) for f in json.load(open(a.dong, encoding='utf-8'))['features']]
    pop, src_day = load_spop(a.spop_dir, at)
    # 길 끝점(노드)을 동에 배정
    nodes = [n for n in net.getNodes() if n.getIncoming() or n.getOutgoing()]
    pdongs = [(cd, nm, prep(g), g) for cd, nm, g in dongs]
    node_dong, by_dong = {}, collections.defaultdict(list)
    for n in nodes:
        lon, lat = net.convertXY2LonLat(*n.getCoord())
        p = Point(lon, lat)
        for cd, nm, pg, g in pdongs:
            if g.bounds[0] <= lon <= g.bounds[2] and g.bounds[1] <= lat <= g.bounds[3] and pg.contains(p):
                node_dong[n.getID()] = cd; by_dong[cd].append(n); break
    # 노드 가중치: 지하철 통로·횡단보도·건물 출입에 닿은 노드는 사람이 더 많이 지남
    W = {'subway': 1.0 if a.subway else 6.0, 'crossing': 1.5, 'building': 2.0, 'park': 1.2}
    # 전통시장 근처(150m) 노드: 점포수에 비례해 최대 16배 (S-DoT 비교에서 시장 쪽이 실제의 1/5~1/7, 첫 시도 최대 4.75배는 효과가 작았음)
    mw, mk_n = {}, 0
    if a.markets and os.path.exists(a.markets):
        ngrid = collections.defaultdict(list)
        for n in nodes:
            x, y = n.getCoord(); ngrid[(int(x // 150), int(y // 150))].append(n)
        for m in json.load(open(a.markets, encoding='utf-8')):
            x, y = net.convertLonLat2XY(m['lon'], m['lat']); gx, gy = int(x // 150), int(y // 150)
            f = 1.0 + min(m['n'], 1500) / 100.0
            hit = False
            for dx in (-1, 0, 1):
                for dy in (-1, 0, 1):
                    for n in ngrid.get((gx + dx, gy + dy), ()):
                        if math.hypot(n.getCoord()[0] - x, n.getCoord()[1] - y) <= 150:
                            mw[n.getID()] = max(mw.get(n.getID(), 1.0), f); hit = True
            mk_n += hit
    # S-DoT 센서 보정: 실측/시뮬 비율 f 를 센서 150m 안 노드 가중치에 곱함 (거리에 따라 f**(1-d/150) 로 부드럽게)
    sw, sw_n = {}, 0
    if a.sdot_w and os.path.exists(a.sdot_w):
        sgrid2 = collections.defaultdict(list)
        for n in nodes:
            x, y = n.getCoord(); sgrid2[(int(x // 150), int(y // 150))].append(n)
        for lon, lat, f in json.load(open(a.sdot_w, encoding='utf-8')):
            x, y = net.convertLonLat2XY(lon, lat); gx, gy = int(x // 150), int(y // 150); hit = False
            for dx in (-1, 0, 1):
                for dy in (-1, 0, 1):
                    for n in sgrid2.get((gx + dx, gy + dy), ()):
                        d = math.hypot(n.getCoord()[0] - x, n.getCoord()[1] - y)
                        if d <= 150:
                            sw[n.getID()] = sw.get(n.getID(), 1.0) * (f ** (1.0 - d / 150.0)); hit = True
            sw_n += hit
        for k in sw:
            sw[k] = min(12.0, max(0.2, sw[k]))
    # 상가 연면적 가중치 (12/8): S-DoT 4001번대 센서에서 '200m 안 상가 연면적' 순위상관 hold 0.74 / LOO 0.60 (현재 시뮬 0.38 / 0.20)
    def grid_weight(path, R, beta, cap):
        """노드 R m 안 연면적 합 t → (1 + t/1000㎡) ** beta (최대 cap)"""
        out = {}
        if not path or not os.path.exists(path):
            return out
        G = json.load(gzip.open(path, 'rt', encoding='utf-8')); gc = G['c']; gd = {(i, j): v for i, j, v in G['g']}
        kk = int(R // gc) + 1
        for n in nodes:
            lon, lat = net.convertXY2LonLat(*n.getCoord())
            x = (lon - G['o'][0]) * G['kx']; y = (lat - G['o'][1]) * G['ky']; gx, gy = int(x // gc), int(y // gc); t = 0.0
            for i in range(gx - kk, gx + kk + 1):
                for j in range(gy - kk, gy + kk + 1):
                    v = gd.get((i, j))
                    if v and math.hypot((i + 0.5) * gc - x, (j + 0.5) * gc - y) <= R:
                        t += v
            if t > 0:
                out[n.getID()] = min(cap, (1.0 + t / 1000.0) ** beta)
        return out
    shw = grid_weight(a.shop_grid, 200, a.shop_beta, a.shop_cap); shop_n = len(shw)
    ofw = grid_weight(a.office_grid, 400, a.office_beta, 10.0); office_n = len(ofw)
    def nweight(n):
        w = 1.0
        for e in list(n.getIncoming()) + list(n.getOutgoing()):
            w = max(w, W.get(e.getType(), 1.0))
        return w * mw.get(n.getID(), 1.0) * sw.get(n.getID(), 1.0) * shw.get(n.getID(), 1.0) * ofw.get(n.getID(), 1.0)
    # 실시간 인구 비율 (주요 장소: 지금 인구 / 그 장소가 속한 동 생활인구 평소값 비교 대신, 장소 혼잡도 단계로 가볍게 반영)
    boost_area = []
    if a.ppl_file and a.hotspots and os.path.exists(a.ppl_file) and os.path.exists(a.hotspots):
        LV = {'여유': 0.8, '보통': 1.0, '약간 붐빔': 1.3, '붐빔': 1.6}
        areas = json.load(open(a.ppl_file, encoding='utf-8')).get('areas', {})
        for h in json.load(open(a.hotspots, encoding='utf-8')).get('features', []):
            v = areas.get(h['properties'].get('AREA_CD')) or {}
            lvl = v.get('lvl')
            if lvl in LV and LV[lvl] != 1.0:
                boost_area.append((prep(shape(h['geometry'])), LV[lvl]))
    # 동별 출발 수
    T = (a.warmup + a.minutes) * 60
    avg_walk = (TRIP_MIN + TRIP_MAX) / 2 / WALK_SPEED
    trips = []
    total_walkers = 0.0
    for cd, ns in by_dong.items():
        p = pop.get(cd)
        if not p or not ns or not cd.startswith(a.gu):   # 이 구 보행망만 받았으므로 이 구 동만 (옆 구 동은 경계 노드 몇 개뿐)
            continue
        # 동 전체 중 이 도로망에 들어온 부분만큼 (노드 수 비율로 근사: 동 경계 안 노드가 도로망 밖에도 있을 수 있음)
        walkers = p * a.share
        total_walkers += walkers
        rate = walkers / avg_walk          # 초당 출발 수 (정상 상태에서 걷는 사람 수 = 출발률 × 평균 걷는 시간)
        n_dep = rate * T
        ws = [nweight(n) for n in ns]
        k = int(n_dep) + (1 if random.random() < n_dep - int(n_dep) else 0)
        for _ in range(k):
            o = random.choices(ns, ws)[0]
            ox, oy = o.getCoord()
            if boost_area:
                lon, lat = net.convertXY2LonLat(ox, oy); pt = Point(lon, lat)
                f = next((b for pg, b in boost_area if pg.contains(pt)), 1.0)
                if f < 1.0 and random.random() > f:
                    continue
                if f > 1.0 and random.random() < f - 1.0:
                    trips.append((random.uniform(0, T), o, None))
            trips.append((random.uniform(0, T), o, None))
    # 도착지: 출발지에서 200m~1.2km 떨어진 노드 (가중치 적용)
    allw = [(n, nweight(n)) for n in nodes]
    grid = collections.defaultdict(list)
    for n, w in allw:
        x, y = n.getCoord(); grid[(int(x // 300), int(y // 300))].append((n, w))
    def pick_far(o, rmin, rmax):
        ox, oy = o.getCoord(); gx, gy = int(ox // 300), int(oy // 300)
        cand = []
        k = int(rmax // 300) + 1
        for dx in range(-k, k + 1):
            for dy in range(-k, k + 1):
                for n, w in grid.get((gx + dx, gy + dy), ()):
                    d = math.hypot(n.getCoord()[0] - ox, n.getCoord()[1] - oy)
                    if rmin <= d <= rmax:
                        cand.append((n, w))
        return random.choices([c[0] for c in cand], [c[1] for c in cand])[0] if cand else None
    # 지하철: 그 시간 내리는 사람은 출구에서 나와 걷고, 타는 사람은 출구로 걸어 들어감 (교통카드 승하차 인원 그대로)
    sub_walk, sub_st = 0, 0
    if a.subway and os.path.exists(a.subway):
        sj = json.load(open(a.subway, encoding='utf-8'))
        sgrid = collections.defaultdict(list)
        for n in nodes:
            x, y = n.getCoord(); sgrid[(int(x // 100), int(y // 100))].append(n)
        def near_node(lon, lat, r):
            x, y = net.convertLonLat2XY(lon, lat); gx, gy = int(x // 100), int(y // 100); best, bd = None, r
            for dx in (-1, 0, 1):
                for dy in (-1, 0, 1):
                    for n in sgrid.get((gx + dx, gy + dy), ()):
                        d = math.hypot(n.getCoord()[0] - x, n.getCoord()[1] - y)
                        if d < bd:
                            bd, best = d, n
            return best
        gu_d = [prep(g) for cd, _, g in dongs if cd.startswith(a.gu)]
        n_gen = len(trips)
        for st in sj.get('st', []):
            if not any(g.contains(Point(st['lon'], st['lat'])) for g in gu_d):
                continue   # 이 구 밖의 역 (옆 구 시뮬레이션에서 셈)
            pts = st.get('ex') or [[st['lon'], st['lat']]]
            exn = [n for n in (near_node(p[0], p[1], 80 if st.get('ex') else 120) for p in pts) if n]
            if not exn:
                continue   # 이 도로망(구) 밖의 역
            sub_st += 1
            for kind, flow in (('off', st.get('off', 0)), ('on', st.get('on', 0))):
                n_dep = flow / 3600.0 * T * a.sub_scale
                k = int(n_dep) + (1 if random.random() < n_dep - int(n_dep) else 0)
                for _ in range(k):
                    e = random.choice(exn)
                    far = pick_far(e, SUB_MIN, SUB_MAX)
                    if far is None:
                        continue
                    trips.append((random.uniform(0, T), e, far) if kind == 'off' else (random.uniform(0, T), far, e))
                    sub_walk += 1
        # 지하철 이용객도 생활인구 안에 들어 있으므로, 같은 수만큼 일반 보행 출발을 뺌 (최대 절반)
        drop = min(sub_walk, n_gen // 2)
        if drop:
            gen_idx = random.sample(range(n_gen), drop)
            ds = set(gen_idx); trips = [t for i, t in enumerate(trips) if i not in ds]
    persons = []
    for i, (t0, o, dn) in enumerate(sorted(trips, key=lambda t: t[0])):
        if dn is None:
            dn = pick_far(o, TRIP_MIN, TRIP_MAX)
        if dn is None:
            continue
        oe = (list(o.getOutgoing()) + list(o.getIncoming()))[0]
        de = (list(dn.getIncoming()) + list(dn.getOutgoing()))[0]
        if oe.getID() == de.getID():
            continue
        persons.append((t0, oe.getID(), de.getID()))
    os.makedirs(a.work, exist_ok=True)
    rou = os.path.join(a.work, 'ped.rou.xml')
    with open(rou, 'w') as f:
        f.write('<routes>\n  <vType id="ped" vClass="pedestrian" speed="1.3" speedDev="0.15"/>\n')
        for i, (t0, oe, de) in enumerate(persons):
            f.write('  <person id="p%d" depart="%.1f" type="ped"><personTrip from="%s" to="%s"/></person>\n' % (i, t0, oe, de))
        f.write('</routes>\n')
    A.log('보행: %s 기준 생활인구 %s (같은 요일·%02d시), 동 %d곳, 걷는 사람 약 %d명, 출발 %d명 (지하철 역 %d곳에서 %d명)' % (
        at.strftime('%Y-%m-%d %H:%M'), src_day, at.hour, len(by_dong), total_walkers, len(persons), sub_st, sub_walk))
    fcd = os.path.join(a.work, 'fcd.xml')
    subprocess.run([tool('sumo'), '-n', a.ped_net, '-r', rou,
                    '--begin', '0', '--end', str(T), '--pedestrian.model', 'nonInteracting', '--ignore-route-errors',
                    '--fcd-output', fcd, '--fcd-output.geo', '--device.fcd.period', str(a.fcd_dt), '--device.fcd.begin', str(a.warmup * 60),
                    '--no-step-log', '--no-warnings', '--step-length', '1'], check=True)
    A.FCD_DT = a.fcd_dt
    meta = {'kind': 'ped', 'gen': kst_now().strftime('%Y-%m-%d %H:%M'), 'at': at.strftime('%Y-%m-%d %H:%M'), 'spop_day': src_day,
            'walkers': round(total_walkers), 'share': a.share, 'sub_trips': sub_walk, 'sub_st': sub_st, 'sub_per_h': round(sub_walk * 3600.0 / T), 'mk': mk_n, 'sw': sw_n, 'shop_n': shop_n, 'sub_scale': a.sub_scale, 'hour_f': hour_f, 'office_n': office_n, 'office_beta': a.office_beta if office_n else None, 'shop_beta': a.shop_beta if shop_n else None,
            'src': '서울특별시·KT 서울시 통신데이터(생활인구), 서울시 도보 네트워크 공간정보, 통계청 SGIS 행정동 경계' + (', 서울시·서울교통공사 지하철 승하차(교통카드), OpenStreetMap 출구' if sub_walk else '')}
    if a.fc:
        meta['fc'] = at.strftime('%Y-%m-%d %H:00')
    gu_shape = None
    try:
        for f in json.load(open(os.path.join(os.path.dirname(os.path.abspath(__file__)), 'seoul_gu.json'), encoding='utf-8'))['features']:
            if str(f['properties'].get('sig')) == a.gu:
                g = shape(f['geometry']); gu_shape = g if gu_shape is None else gu_shape.union(g)
    except Exception:
        gu_shape = None
    A.pack(fcd, a.out, a.gu, a.minutes, a.ped_net, a.warmup, meta=meta, gu_shape=gu_shape)


if __name__ == '__main__':
    main()
