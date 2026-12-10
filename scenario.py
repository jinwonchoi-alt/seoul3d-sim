# -*- coding: utf-8 -*-
"""시나리오 비교 (12/9, WhiteOS 1단계 핵심): 보정이 끝난 경로로 '기준'과 '조건을 바꾼 시나리오'를 같은 조건으로 돌려 도로별 차이를 냄.

사용:
  python scenario.py --net 11650.net.xml.gz --routes calibrated3.rou.xml --scenario s.json --out diff.json [--minutes 60] [--micro]

시나리오 파일(s.json) 예:
  {"name": "강남대로 일부 통제 + 강남역 행사",
   "close": [{"road": "강남대로", "bbox": [127.024, 37.495, 127.030, 37.503]},   # 이름 + 범위(경도1,위도1,경도2,위도2) 안 구간 양방향
             {"edges": ["1220012345"]}],                                         # 또는 구간 id 직접
   "add":   [{"lon": 127.0276, "lat": 37.4979, "r": 400, "vph": 1500, "mode": "out"}]}  # 행사: 반경 r m 안으로 in / 밖으로 out / both, 시간당 대수
             # far: 'fringe'(기본, 상대편 80%는 도로망 경계 큰길 — 구 밖에서 오고 감, local_share 로 구 안 비율) 또는 'random'(구 안 임의 도로)
- 통제: 통제 구간을 망에서 빼고, 그 구간을 지나던 차만 같은 출발·도착으로 경로를 다시 찾음(못 찾으면 '갈 수 없음'으로 셈)
- 추가 수요: 행사 지점 반경 안 도로 ↔ 구 전체 임의 도로(길이 비례) 사이 차를 더함
- 기준·시나리오 모두 같은 방식(기본 메소, --micro 면 정밀)으로 돌려 앞 10분은 버리고 비교
"""
import os, sys, json, math, random, argparse, subprocess, shutil, gzip
import xml.etree.ElementTree as ET


def sumo_home():
    h = os.environ.get('SUMO_HOME')
    if h:
        return h
    import sumo
    return os.path.dirname(sumo.__file__)


def tool(home, name):
    p = os.path.join(home, 'bin', name)
    return p if os.path.exists(p) else name


def run(cmd):
    r = subprocess.run(cmd, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True)
    if r.returncode:
        sys.stderr.write(r.stdout[-3000:])
        raise SystemExit('실패: %s' % ' '.join(cmd[:3]))
    return r.stdout


def log(*a):
    print('[시나리오]', *a, flush=True)


def read_vehicles(rou):
    """(id, depart, edges 목록, 속성 dict)"""
    out = []
    for ev, el in ET.iterparse(rou, events=('end',)):
        if el.tag == 'vehicle':
            r = el.find('route')
            if r is not None and r.get('edges'):
                a = {k: v for k, v in el.attrib.items() if k not in ('id', 'depart')}
                out.append((el.get('id'), float(el.get('depart')), r.get('edges').split(), a))
            el.clear()
    return out


def tile(vehs, minutes):
    """15분치 보정 수요를 반복해 minutes 분으로 (같은 시간대가 이어진다고 봄)"""
    T = max(900.0, math.ceil(max(v[1] for v in vehs) / 300.0) * 300.0)
    out = []
    k = 0
    while k * T < minutes * 60:
        for vid, dep, edges, a in vehs:
            d = dep + k * T
            if d < minutes * 60:
                out.append(('%s_k%d' % (vid, k), d, edges, a))
        k += 1
    out.sort(key=lambda v: v[1])
    return out, T


def write_routes(path, vehs):
    with open(path, 'w', encoding='utf-8') as f:
        f.write('<routes>\n')
        for vid, dep, edges, a in vehs:
            attrs = ''.join(' %s="%s"' % (k, v) for k, v in a.items())
            f.write('  <vehicle id="%s" depart="%.2f"%s><route edges="%s"/></vehicle>\n' % (vid, dep, attrs, ' '.join(edges)))
        f.write('</routes>\n')


def closed_edges(net, sc):
    out = set()
    for c in sc.get('close', []):
        if c.get('edges'):
            out.update(e for e in c['edges'] if net.hasEdge(e))
            continue
        road = (c.get('road') or '').replace(' ', '')
        x1, y1, x2, y2 = c['bbox']
        for e in net.getEdges():
            if e.getFunction() == 'internal' or road not in (e.getName() or '').replace(' ', ''):
                continue
            sh = e.getShape()
            lon, lat = net.convertXY2LonLat(*sh[len(sh) // 2])
            if min(x1, x2) <= lon <= max(x1, x2) and min(y1, y2) <= lat <= max(y1, y2):
                out.add(e.getID())
    return out


def edges_near(net, lon, lat, r):
    x, y = net.convertLonLat2XY(lon, lat)
    return [e for e, d in net.getNeighboringEdges(x, y, r)
            if e.getFunction() != 'internal' and e.allows('passenger') and e.getLength() >= 20]


def duaroute(home, net, trips, out, work, weights=None):
    # weights: 기준 시뮬의 도로별 실제 통행시간(edgeData) → 막히는 길을 피하는 우회 (빈 도로 가정 최단경로는 기준보다 빨라 보이는 착시)
    run([tool(home, 'duarouter'), '-n', net, '--route-files', trips, '-o', out, '--ignore-errors',
         '--no-warnings', '--no-step-log', '--routing-threads', '2'] + (['--weight-files', weights, '--weight-attribute', 'traveltime'] if weights else []))
    return read_vehicles(out) if os.path.exists(out) else []


def simulate(home, net, rou, work, tag, minutes, warm, micro, vt, seed=None):
    md = os.path.join(work, 'md_%s.xml' % tag)
    ti = os.path.join(work, 'ti_%s.xml' % tag)
    add = os.path.join(work, 'md_%s.add.xml' % tag)
    with open(add, 'w') as f:
        f.write('<additional><edgeData id="md" file="%s" begin="%d" end="%d"/></additional>' % (md, warm * 60, minutes * 60))
    cmd = [tool(home, 'sumo'), '-n', net, '-r', rou, '--begin', '0', '--end', str(minutes * 60 + 1800),
           '--time-to-teleport', '300', '--ignore-route-errors', '--no-step-log', '--no-warnings',
           '--step-length', '1', '-a', add + (',' + vt if vt else ''), '--tripinfo-output', ti]
    if not micro:
        cmd += ['--mesosim']
    if seed is not None:
        cmd += ['--seed', str(seed)]
    import time
    t0 = time.time()
    run(cmd)
    log('%s 시뮬 %.0f초' % (tag, time.time() - t0))
    return md, ti


def read_md(md):
    d = {}
    for ev, el in ET.iterparse(md, events=('end',)):
        if el.tag == 'edge':
            d[el.get('id')] = {'entered': float(el.get('entered', 0) or 0), 'tt': float(el.get('traveltime', 0) or 0),
                               'ss': float(el.get('sampledSeconds', 0) or 0), 'speed': float(el.get('speed', 0) or 0)}
            el.clear()
    return d


def read_ti(ti, t_from):
    d = {}
    for ev, el in ET.iterparse(ti, events=('end',)):
        if el.tag == 'tripinfo':
            if float(el.get('depart')) >= t_from:
                d[el.get('id')] = (float(el.get('duration')), float(el.get('routeLength')))
            el.clear()
    return d


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument('--net', required=True)
    ap.add_argument('--routes', required=True, help='보정이 끝난 경로 (sim_auto 작업 폴더의 calibrated*.rou.xml)')
    ap.add_argument('--scenario', required=True)
    ap.add_argument('--out', required=True)
    ap.add_argument('--minutes', type=int, default=60)
    ap.add_argument('--warm', type=int, default=10, help='앞에서 버리는 분')
    ap.add_argument('--micro', action='store_true', help='정밀(미시) 모드. 기본은 메소(빠름)')
    ap.add_argument('--work', default=None)
    ap.add_argument('--vt', default=None, help='차량 특성 파일(vt.add.xml), 있으면 둘 다 같이 씀')
    ap.add_argument('--seed', type=int, default=7)
    ap.add_argument('--top', type=int, default=300)
    ap.add_argument('--gu', default='', help='요약에 적을 구 이름/코드')
    ap.add_argument('--counts-at', default='', help='요약에 적을 기준 교통량 시각')
    ap.add_argument('--seeds', type=int, default=3, help='시나리오·비교 기준을 몇 번(시드) 돌려 평균할지')
    a = ap.parse_args()
    home = sumo_home()
    sys.path.insert(0, os.path.join(home, 'tools'))
    import sumolib
    random.seed(a.seed)
    sc = json.load(open(a.scenario, encoding='utf-8'))
    work = os.path.abspath(a.work or os.path.join(os.path.dirname(os.path.abspath(a.out)), 'scen_work'))
    shutil.rmtree(work, ignore_errors=True); os.makedirs(work)
    net = sumolib.net.readNet(a.net)

    # 1) 기준 수요 (15분치 → minutes 분)
    base_v, T = tile(read_vehicles(a.routes), a.minutes)
    base_rou = os.path.join(work, 'base.rou.xml'); write_routes(base_rou, base_v)
    log('기준 차량 %d대 (보정 %d초 수요를 %d분으로 반복)' % (len(base_v), T, a.minutes))

    # 기준을 먼저 돌려 도로별 실제 통행시간을 얻음 (우회·추가 수요 경로 찾기에 씀)
    mdb, tib = simulate(home, a.net, base_rou, work, 'base', a.minutes, a.warm, a.micro, a.vt)

    # 2) 통제 → 망에서 빼고, 지나던 차만 다시 경로
    closed = closed_edges(net, sc)
    net2 = a.net
    keep, moved, lost, n_rr = [], 0, 0, 0
    if closed:
        net2 = os.path.join(work, 'scen.net.xml.gz')
        run([tool(home, 'netconvert'), '-s', a.net, '--remove-edges.explicit', ','.join(sorted(closed)), '-o', net2, '--no-warnings'])
        trips = os.path.join(work, 'reroute.trips.xml')
        with open(trips, 'w', encoding='utf-8') as f:
            f.write('<routes>\n')
            for vid, dep, edges, at in base_v:
                if not closed.intersection(edges):
                    keep.append((vid, dep, edges, at)); continue
                ok = [e for e in edges if e not in closed]
                # 출발·도착이 통제 구간이면 통제 구간 바로 앞/뒤의 열린 구간으로
                if os.environ.get('SCEN_UPSTREAM', '2') != '0':
                    # 12/10: 통제 구간 위에서 출발/도착하는 차는 통제 구간 '바깥쪽'(출발은 상류, 도착은 하류)으로 옮김 — 다리 위 출발 차가 강을 안 건너는 문제
                    if os.environ.get('SCEN_UPSTREAM', '2') == '2' and '_BF' not in globals():
                        globals()['_BF'] = read_md(mdb); globals()['_RNG'] = random.Random(11)
                    def _walk(e0, up):
                        if os.environ.get('SCEN_UPSTREAM', '2') == '2':
                            # 기준 교통량 비례로 상류/하류를 따라 최대 3km 이동 (짧은 보정 경로의 출발·도착지를 넓힘)
                            e = net.getEdge(e0); dist = 0.0; last = None
                            for _ in range(80):
                                # 통제 구간이 여러 개 이어져 있으면 그 구간들을 지나서 바깥까지 감(통제 구간에서는 멈추지 않음)
                                nx = [x for x in (e.getIncoming() if up else e.getOutgoing()) if x.getFunction() != 'internal' and x.allows('passenger')]
                                if not nx: break
                                w = [max(1.0, _BF.get(x.getID(), {}).get('entered', 0)) for x in nx]
                                e = _RNG.choices(nx, weights=w)[0]
                                if e.getID() in closed: continue
                                last = e.getID(); dist += e.getLength()
                                if dist >= 3000: break
                            return last
                        e = net.getEdge(e0)
                        for _ in range(10):
                            nx = [x for x in (e.getIncoming() if up else e.getOutgoing()) if x.getFunction() != 'internal' and x.allows('passenger')]
                            if not nx: return None
                            e = max(nx, key=lambda x: x.getLaneNumber() * x.getSpeed())
                            if e.getID() not in closed: return e.getID()
                        return None
                    fr = edges[0] if edges[0] not in closed else _walk(edges[0], True)
                    to = edges[-1] if edges[-1] not in closed else _walk(edges[-1], False)
                else:
                    fr = edges[0] if edges[0] not in closed else next((e for e in edges if e not in closed), None)
                    to = edges[-1] if edges[-1] not in closed else next((e for e in reversed(edges) if e not in closed), None)
                if not fr or not to or fr == to:
                    lost += 1; continue
                if float(os.environ.get('SCEN_DROP', '0.5') or 0) > 0:
                    # 12/10: 통행 포기·시간/수단 변경 — 통제 구간을 지나던 차 중 이 비율은 다시 나타나지 않음 (잠수교 08시 실측 약 0.5)
                    if '_DRNG' not in globals(): globals()['_DRNG'] = random.Random(23)
                    if _DRNG.random() < float(os.environ.get('SCEN_DROP', '0.5')):
                        globals()['_NDROP'] = globals().get('_NDROP', 0) + 1; continue
                moved += 1
                f.write('  <trip id="%s" depart="%.2f" from="%s" to="%s" departLane="best" departSpeed="max"/>\n' % (vid, dep, fr, to))
            f.write('</routes>\n')
        rr = duaroute(home, net2, trips, os.path.join(work, 'reroute.rou.xml'), work, mdb)
        n_aff = moved + lost
        lost = n_aff - len(rr)
        n_rr = len(rr)
        log('통제 구간 %d곳, 지나던 차 %d대 → 경로 다시 찾음 %d대, 갈 수 없음 %d대' % (len(closed), n_aff, n_rr, lost))
        if globals().get('_NDROP'): log('통행 포기(SCEN_DROP) %d대' % _NDROP)
        scen_v = keep + [(vid, dep, e, {'departLane': 'best', 'departSpeed': 'max'}) for vid, dep, e, _ in rr]
        # 대조군: 같은 차를 통제 없이 같은 방식(기준 통행시간)으로 다시 경로 → 비교 기준. 경로 다시 찾기 자체의 효과(기준 경로가 최적이 아님)를 빼고 통제 효과만 남김
        cr = duaroute(home, a.net, trips, os.path.join(work, 'control.rou.xml'), work, mdb)
        ctl_v = keep + [(vid, dep, e, {'departLane': 'best', 'departSpeed': 'max'}) for vid, dep, e, _ in cr]
        ctl_v.sort(key=lambda v: v[1])
        ctl_rou = os.path.join(work, 'control.rou.xml.sel'); write_routes(ctl_rou, ctl_v)
    else:
        scen_v = list(base_v)

    # 3) 추가 수요(행사)
    added = 0
    if sc.get('add'):
        pool = [e for e in net.getEdges() if e.getFunction() != 'internal' and e.allows('passenger') and e.getLength() >= 50 and e.getID() not in closed]
        wts = [e.getLength() for e in pool]
        # 도로망 경계(밖으로 나가는/밖에서 들어오는 구간): 행사 관객 대부분은 구 밖에서 오고 감 → 차로×속도 비례로 고름
        def _rev(e, o):
            return o.getToNode() == e.getFromNode() and o.getFromNode() == e.getToNode()
        exits = [e for e in pool if all(_rev(e, o) for o in e.getToNode().getOutgoing()) and e.getLaneNumber() >= 2]
        enters = [e for e in pool if all(_rev(e, o) for o in e.getFromNode().getIncoming()) and e.getLaneNumber() >= 2]
        w_ex = [e.getLaneNumber() * e.getSpeed() for e in exits]; w_en = [e.getLaneNumber() * e.getSpeed() for e in enters]
        log('도로망 경계 구간: 나가는 %d곳, 들어오는 %d곳' % (len(exits), len(enters)))
        trips = os.path.join(work, 'add.trips.xml')
        with open(trips, 'w', encoding='utf-8') as f:
            f.write('<routes>\n')
            for i, ad in enumerate(sc['add']):
                near = [e for e in edges_near(net, ad['lon'], ad['lat'], ad.get('r', 400)) if e.getID() not in closed]
                if not near:
                    log('추가 수요 %d: 반경 안 도로 없음' % i); continue
                n = int(round(ad['vph'] * a.minutes / 60.0))
                mode = ad.get('mode', 'both')
                for j in range(n):
                    dep = random.uniform(0, a.minutes * 60)
                    inn = mode == 'in' or (mode == 'both' and j % 2 == 0)
                    fringe = ad.get('far', 'fringe') == 'fringe' and random.random() >= ad.get('local_share', 0.2)
                    if fringe and (enters if inn else exits):
                        far = random.choices(enters, w_en)[0].getID() if inn else random.choices(exits, w_ex)[0].getID()
                    else:
                        far = random.choices(pool, wts)[0].getID()
                    nr = random.choice(near).getID()
                    fr, to = (far, nr) if inn else (nr, far)
                    if fr != to:
                        f.write('  <trip id="add%d_%d" depart="%.2f" from="%s" to="%s" departLane="best" departSpeed="max"/>\n' % (i, j, dep, fr, to))
            f.write('</routes>\n')
        ar = duaroute(home, net2, trips, os.path.join(work, 'add.rou.xml'), work, mdb)
        added = len(ar)
        scen_v += [(vid, dep, e, {'departLane': 'best', 'departSpeed': 'max'}) for vid, dep, e, _ in ar]
        log('추가 수요 %d대' % added)
    scen_v.sort(key=lambda v: v[1])
    scen_rou = os.path.join(work, 'scen.rou.xml'); write_routes(scen_rou, scen_v)

    # 4) 같은 방식으로 둘 다 돌림
    # 시나리오·비교 기준을 시드 여러 개로 돌려 평균 (한 번만 돌리면 시드 흔들림이 통제 효과보다 클 수 있음: 서초 평균속도 ±3%)
    B0 = read_md(mdb) if closed else None
    ref_rou, ref_net = (ctl_rou, a.net) if closed else (base_rou, a.net)
    Bs, Ss, tibs, tiss = [], [], [], []
    for k in range(a.seeds):
        sd = 23 + k * 1000
        m1, t1 = simulate(home, ref_net, ref_rou, work, 'ref%d' % k, a.minutes, a.warm, a.micro, a.vt, sd)
        m2, t2 = simulate(home, net2, scen_rou, work, 'scen%d' % k, a.minutes, a.warm, a.micro, a.vt, sd)
        Bs.append(read_md(m1)); Ss.append(read_md(m2)); tibs.append(t1); tiss.append(t2)
    def avg(Ms):
        out = {}
        for eid in set().union(*Ms):
            vs = [M.get(eid, {'entered': 0, 'tt': 0, 'ss': 0, 'speed': 0}) for M in Ms]
            out[eid] = {k: sum(v[k] for v in vs) / len(vs) for k in ('entered', 'tt', 'ss', 'speed')}
            out[eid]['sd'] = (sum((v['entered'] - out[eid]['entered']) ** 2 for v in vs) / max(1, len(vs) - 1)) ** 0.5
        return out
    B, S = avg(Bs), avg(Ss)
    tib, tis = tibs[0], tiss[0]
    tb, ts = read_ti(tib, a.warm * 60), read_ti(tis, a.warm * 60)
    hours = (a.minutes - a.warm) / 60.0
    common = [k for k in tb if k in ts]
    aff = set(v[0] for v in base_v if closed.intersection(v[2]))
    def mean(xs):
        return sum(xs) / len(xs) if xs else 0.0
    def netstat(M):
        vkm = vh = 0.0; slow = 0
        for eid, v in M.items():
            if v['ss'] <= 0 or not net.hasEdge(eid):
                continue
            e = net.getEdge(eid)
            vkm += v['entered'] * e.getLength() / 1000.0; vh += v['ss'] / 3600.0
            if v['speed'] < 0.3 * e.getSpeed():
                slow += 1
        return round(vkm), round(vh), round(vkm / vh, 1) if vh else 0, slow
    nb, ns = netstat(B), netstat(S)
    sp_b = [netstat(M)[2] for M in Bs]; sp_s = [netstat(M)[2] for M in Ss]
    n0 = netstat(B0) if B0 else nb
    summ = {
        'name': sc.get('name'), 'gu': a.gu, 'counts_at': a.counts_at, 'mode': 'micro' if a.micro else 'meso', 'minutes': a.minutes, 'warm': a.warm,
        'closed_edges': len(closed), 'rerouted': n_rr, 'unreachable': lost, 'added': added,
        'compare': 'control' if B0 else 'base', 'seeds': a.seeds, 'speed_ref_by_seed': sp_b, 'speed_scen_by_seed': sp_s, 'speed_original': n0[2], 'veh_hours_original': n0[1],
        'veh_km_base': nb[0], 'veh_km_scen': ns[0], 'veh_hours_base': nb[1], 'veh_hours_scen': ns[1],
        'speed_base': nb[2], 'speed_scen': ns[2], 'slow_edges_base': nb[3], 'slow_edges_scen': ns[3],
        'trip_min_base': round(mean([tb[k][0] for k in common]) / 60, 2),
        'trip_min_scen': round(mean([ts[k][0] for k in common]) / 60, 2),
        'trip_min_affected_base': round(mean([tb[k][0] for k in common if k in aff]) / 60, 2),
        'trip_min_affected_scen': round(mean([ts[k][0] for k in common if k in aff]) / 60, 2),
        'trips_compared': len(common), 'trips_affected': len([k for k in common if k in aff]),
        'finished_base': len(tb), 'finished_scen': len(ts),
    }
    rows = []
    for eid in set(B) | set(S):
        b, s = B.get(eid, {}), S.get(eid, {})
        fb, fs = b.get('entered', 0) / hours, s.get('entered', 0) / hours
        if max(fb, fs) < 30:
            continue
        e = net.getEdge(eid) if net.hasEdge(eid) else None
        if e is None or e.getFunction() == 'internal':
            continue
        sh = e.getShape()
        step = max(1, len(sh) // 6)
        pts = [net.convertXY2LonLat(*p) for p in sh[::step]] + [net.convertXY2LonLat(*sh[-1])]
        se = ((b.get('sd', 0) ** 2 + s.get('sd', 0) ** 2) / max(1, a.seeds)) ** 0.5 / hours
        sig = abs(fs - fb) > max(2 * se, 0.15 * fb, 60) if a.seeds > 1 else None
        rows.append({'id': eid, 'nm': e.getName(), 'ln': e.getLaneNumber(), 'len': round(e.getLength()), 'sig': sig,
                     'q0': round(fb), 'q1': round(fs), 'dq': round(fs - fb),
                     'tt0': round(b.get('tt', 0), 1), 'tt1': round(s.get('tt', 0), 1), 'closed': eid in closed,
                     'xy': [[round(x, 5), round(y, 5)] for x, y in pts]})
    rows.sort(key=lambda r: -abs(r['dq']))
    summ['sig_edges'] = sum(1 for r in rows if r['sig'])
    # 도로 이름별 합계 (지도 없이 표로 볼 때)
    byname = {}
    for r in rows:
        k = r['nm'] or '(이름 없음)'
        t = byname.setdefault(k, [0, 0, 0])
        t[0] += r['q0'] * r['len']; t[1] += r['q1'] * r['len']; t[2] += r['len']
    roads = sorted(([k, round(v[0] / v[2]), round(v[1] / v[2])] for k, v in byname.items() if v[2] >= 300), key=lambda t: -abs(t[2] - t[1]))[:30]
    out = {'summary': summ, 'roads': roads, 'edges': rows[:a.top], 'closed': sorted(closed)}
    op = gzip.open if a.out.endswith('.gz') else open
    with op(a.out, 'wt', encoding='utf-8') as f:
        json.dump(out, f, ensure_ascii=False)
    log('요약', json.dumps(summ, ensure_ascii=False))
    for r in [r for r in rows if r['sig']][:15]:
        log('  [의미있음] %-14s %5d → %5d 대/h (%+d)%s' % (r['nm'], r['q0'], r['q1'], r['dq'], ' 통제' if r['closed'] else ''))
    for k, q0, q1 in roads[:12]:
        log('  %-14s %5d → %5d 대/h (%+d)' % (k, q0, q1, q1 - q0))


if __name__ == '__main__':
    main()
